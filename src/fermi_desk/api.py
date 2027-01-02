"""FastAPI read / replay layer for the Fermi desk (Milestone 3, ``docs/MILESTONE_3.md`` Part B).

Design rules:

* **Offline.** No route performs outbound network I/O; every payload is computed from
  the verified local ``data/`` tree, the SQLite queue and ``runs/`` receipts.
* **Same engine, same invariants.** Routes call the exact functions the CLI calls
  (``run_comparison``, ``run_ir_drilldown``, ``run_adversary``, ``JobStore``); nothing
  is re-implemented here, so double-counting rejection, Tier-3 quarantine and the
  ``verified_channels_only`` headline policy hold by construction.
* **Strict inputs.** Pydantic v2 models with literal enums, strict types and bounded
  seeds; job ids must be registered queue ids; no path parameters reach the
  filesystem; no shell execution.
* **Public-host contract (v0.2.3).** ``read_only=True`` serves a fixed seed allowlist
  (default ``(42,)``; any other seed is HTTP 400), refuses the ~17 minute marginalised
  merged comparison (HTTP 400), opens the queue database read-only without ever creating,
  migrating or seeding it (HTTP 503 if it was not pre-seeded) and keeps HTTP 403 on
  run / replay. ``prewarm_app_caches`` fills the seed-42 caches before the first request.
* **Typed queue and board (v0.3.0c).** ``GET /api/queue`` keeps every earlier key and adds,
  per job, ``lane``, ``spec_sha256``, ``assignment_sha256``, ``evidence_status``,
  ``issue_url``, ``as_of_commit`` and a structured ``cli_invocation`` (executable, verb,
  arguments: never a shell string). ``GET /api/board`` returns ``runs/board.json`` as
  ``fermi-desk queue rebuild`` wrote it. Neither route writes a byte: a read-only server
  answers HTTP 503 when the board was not prebuilt, and a read-write one assembles the
  same document in memory.
* **Gaia DR4 audit (v0.3.0e).** ``GET /api/radio/gaia-dr4`` serves the read-only summary of
  the pinned, dual-mirror-verified overlay (``inference.gaia_dr4_summary``), prewarmed at
  start-up. ``/api/radio/drilldown``, ``/api/compare`` and ``/api/infrared/drilldown`` are
  unchanged; the completed queue job carries the realized decision as ``linked_evidence``.
* **JSON-safe.** Non-finite floats (``inf`` / ``nan``) are emitted as ``null``; every
  ``gaia_dr3_source_id`` (and any integer beyond +-(2^53 - 1)) is emitted as a decimal
  string, because JavaScript rounds larger JSON numbers silently (ruling v0.2.1-R4).
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

import astropy.units as u
import numpy as np
import pandas as pd
import yaml
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from fermi_desk import __version__
from fermi_desk.errors import (
    DoubleCountingError,
    FermiDeskError,
    QueueStateError,
    QueueUnavailableError,
    SchemaValidationError,
)
from fermi_desk.inference import background_field
from fermi_desk.inference.engine import (
    CHANNELS,
    RECEIPT_SCHEMA_VERSION,
    RunConfig,
    git_state,
    radiometer,
    results_digest,
    run_comparison,
)
from fermi_desk.intake import ledger as board_ledger
from fermi_desk.models import radio
from fermi_desk.models.expansion import C_KPC_PER_GYR, FINITE_DISK
from fermi_desk.queue import runners
from fermi_desk.queue.store import JOB_DEFINITIONS, JobDefinition, JobStore
from fermi_desk.registry import (
    FactorGraph,
    load_cosmic_table3_claim,
    load_factor_graph,
    load_fits_gate2,
    load_fixed_power_recovery,
    load_large_n,
    load_sensitivity_ledger,
    load_sigma_sys_calibration,
    load_unwise_gate,
    resolve_pointing_groups,
    run_validation,
)
from fermi_desk.schemas import (
    REJECT_DUPLICATE_POINTING_GROUP,
    UNION_TARGETS_BY_POINTING,
    PointingMergePolicy,
    validate_pointing_merge_policy,
)

PAIR = ("frequent_slow_expanders", "rare_fast_expanders")
IR_PAIR = ("quiet_expanders", "partial_dyson_conspicuous")
LOCAL_VALIDITY_KPC = 8.0
MAX_SEED = 2**32 - 1
DEV_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
JOB_ID_RE = re.compile(r"^[a-z0-9_]{1,80}$")
RUNS_FEED_LIMIT = 50
QUEUE_SCHEMA_VERSION = "fermi-desk/v0.3/p1/queue/1"
# Local state under runs/ that is not a run receipt: the materialised board and the
# Data-Lane envelopes `fermi-desk submit` assembles.
RUNS_FEED_EXCLUDED_NAMES = (board_ledger.BOARD_NAME,)
RUNS_FEED_EXCLUDED_DIRS = ("submissions",)
READ_ONLY_DETAIL = "Server is running in read-only mode; run or replay jobs locally via CLI."
# v0.2.3 public-host contract: a read-only server answers these seeds only, so every
# seeded request stays inside the pre-warmable caches.
READ_ONLY_DEFAULT_SEEDS: tuple[int, ...] = (42,)
PREWARM_SEED = 42
# v0.3.3 public-host compare guard. At most this many uncached /api/compare computations
# run at once (create_app(compare_cold_limit=...) or $FERMI_DESK_COMPARE_COLD_LIMIT); a
# further cold key is refused with HTTP 503 and Retry-After instead of queueing a thread.
COMPARE_COLD_LIMIT_ENV = "FERMI_DESK_COMPARE_COLD_LIMIT"
COMPARE_COLD_LIMIT_DEFAULT = 2
COMPARE_RETRY_AFTER_S = 30
COMPARE_CACHE_SIZE = 128
# v0.3.3 response headers. The Content-Security-Policy is report-only: it describes the
# built Vite bundle (same-origin scripts, inline styles and SVG, data: icons) and cannot
# break a page if that description is wrong.
CSP_REPORT_ONLY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; object-src 'none'; "
    "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy-Report-Only": CSP_REPORT_ONLY,
}

Seed = Annotated[StrictInt, Field(ge=0, le=MAX_SEED)]
ChannelName = Literal["radio", "infrared", "solar_system"]


def resolve_compare_cold_limit(limit: int | None) -> int:
    """Concurrent cold /api/compare computations allowed: argument, then env, then 2."""
    if limit is None:
        raw = os.environ.get(COMPARE_COLD_LIMIT_ENV, "").strip()
        if not raw:
            return COMPARE_COLD_LIMIT_DEFAULT
        try:
            limit = int(raw)
        except ValueError:
            raise ValueError(f"${COMPARE_COLD_LIMIT_ENV} must be an integer >= 1") from None
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("compare_cold_limit must be an integer >= 1")
    return limit


class _CompareFlight:
    """One in-progress cold compare computation, shared by every request for its key."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: dict | None = None
        self.error: BaseException | None = None


def is_loopback_host(host: str) -> bool:
    """True for bind addresses reachable only from this machine (localhost, 127/8, ::1)."""
    h = host.strip().strip("[]").lower()
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False  # any other hostname may resolve to a routable interface


def resolve_allowed_seeds(
    allowed_seeds: Sequence[int] | None, read_only: bool
) -> tuple[int, ...] | None:
    """The seed allowlist a server enforces: ``None`` means every valid seed.

    An explicit list always applies. Without one, a read-only server answers
    ``READ_ONLY_DEFAULT_SEEDS`` only and a read-write (loopback) server answers any seed.
    """
    if allowed_seeds is None:
        return READ_ONLY_DEFAULT_SEEDS if read_only else None
    seeds = tuple(sorted(set(allowed_seeds)))
    if not seeds:
        raise ValueError("allowed_seeds must name at least one seed")
    for seed in seeds:
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= MAX_SEED:
            raise ValueError(f"allowed seed {seed!r} is not an integer in [0, {MAX_SEED}]")
    return seeds


def prewarm_app_caches(app: FastAPI) -> dict[str, float]:
    """Fill the core seed-42 caches of a desk app; returns seconds spent per target.

    Offline, like every route. Targets: ``/api/health`` validation, the default
    ``thin_disk_2d`` comparison, the ``finite_disk_3d`` uniform comparison, the radio and
    infrared drill-downs, the adversary feed and (v0.2.3b) the ``/api/queue`` load, whose
    linked-evidence blocks are otherwise built on the first Action Queue visit. After it
    returns, ``/api/health`` reports ``prewarmed: true`` and those requests are cache hits.

    The queue target goes through the same ``store()`` as the route: on a read-only server
    it opens the database with SQLite ``mode=ro`` and writes nothing. A target that answers
    HTTP 503 (a read-only host whose queue was not pre-seeded) is recorded in
    ``app.state.prewarm_unavailable`` and skipped, so the rest of the desk still starts;
    any other error propagates.
    """
    timings: dict[str, float] = {}
    unavailable: dict[str, str] = {}
    for name, fn in app.state.prewarm_targets:
        t0 = time.perf_counter()
        try:
            fn()
        except HTTPException as exc:
            if exc.status_code != 503:
                raise
            detail = exc.detail
            unavailable[name] = str(detail.get("error") if isinstance(detail, dict) else detail)
        timings[name] = time.perf_counter() - t0
    app.state.prewarmed = True
    app.state.prewarm_seconds = timings
    app.state.prewarm_unavailable = unavailable
    return timings


# ------------------------------------------------------------------- JSON safety
MAX_SAFE_JSON_INT = 2**53 - 1  # JavaScript's Number.MAX_SAFE_INTEGER
_ID_KEY_SUFFIXES = ("source_id", "star_id", "star_ids")


def _is_id_key(key: str | None) -> bool:
    """Keys that carry catalogue source identifiers (Gaia DR3 ``source_id`` and lists of them)."""
    return key is not None and key.endswith(_ID_KEY_SUFFIXES)


def json_safe(obj: Any, _key: str | None = None) -> Any:
    """Recursively make a payload safe for JSON and for JavaScript consumers.

    * numpy scalars / arrays become plain Python values;
    * non-finite floats become ``None``;
    * ruling v0.2.1-R4: an integer under a source-identifier key (``gaia_dr3_source_id``,
      ``star_ids`` ...) is ALWAYS a decimal string, and so is any other integer whose
      magnitude exceeds 2^53 - 1. Gaia DR3 ids reach ~6.9e18; as JSON numbers they would be
      rounded by ``JSON.parse`` without any error.
    """
    if isinstance(obj, dict):
        return {str(k): json_safe(v, str(k)) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [json_safe(v, _key) for v in obj]
    if isinstance(obj, np.ndarray):
        return [json_safe(v, _key) for v in obj.tolist()]
    if isinstance(obj, bool | np.bool_):
        return bool(obj)
    if isinstance(obj, int | np.integer):
        i = int(obj)
        return str(i) if _is_id_key(_key) or abs(i) > MAX_SAFE_JSON_INT else i
    if isinstance(obj, float | np.floating):
        f = float(obj)
        return f if math.isfinite(f) else None
    return obj


# --------------------------------------------------------------- request models
class CompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    geometry_mode: Literal["thin_disk_2d", "thick_disk_3d", "finite_disk_3d"] = "thin_disk_2d"
    radio_mode: Literal["flat_probability", "distance_scaled_eirp", "fixed_power_eirp"] = (
        "flat_probability"
    )
    # v0.4.0b-prep (ruling v0.4.0b-R4): single mark per request; required iff
    # radio_mode == "fixed_power_eirp", forbidden otherwise. Marks are never combined.
    radio_mark_id: str | None = None
    condition_on_earth_unreached: StrictBool = True
    channels: list[ChannelName] = Field(
        default_factory=lambda: list(CHANNELS), min_length=1, max_length=3
    )
    include_illustrative: StrictBool = False
    seed: Seed = 42
    # v0.2.0. disk_profile is validated for every request and applied to finite_disk_3d
    # only; marginalize_lookback integrates T over its registry log-uniform prior.
    disk_profile: Literal["uniform", "exponential"] = "uniform"
    marginalize_lookback: StrictBool = False
    # v0.2.1. "keep_first" is refused with an explicit MergePolicyError (HTTP 422), never
    # aliased; the default leaves declared pointing extensions out of the run.
    pointing_merge_policy: PointingMergePolicy = REJECT_DUPLICATE_POINTING_GROUP
    # v0.5.0b (ruling v0.5.0-R2): opt-in multi-survey radio selection. None keeps the exact
    # legacy single-survey bl_enriquez_2017_692 path; single-item ["bl_enriquez_2017_692"]
    # canonicalizes identically in the cache key.
    radio_survey_ids: list[str] | None = None

    @field_validator("pointing_merge_policy", mode="before")
    @classmethod
    def _merge_policy(cls, v: object) -> str:
        return validate_pointing_merge_policy(v)

    @field_validator("channels")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("channels must be unique")
        return sorted(v, key=CHANNELS.index)

    @field_validator("radio_survey_ids")
    @classmethod
    def _clean_radio_surveys(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        cleaned = [s.strip() for s in v if isinstance(s, str) and s.strip()]
        if not cleaned or len(cleaned) != len(v):
            raise ValueError("radio_survey_ids must be a non-empty list of non-blank survey IDs")
        return sorted(dict.fromkeys(cleaned))

    @model_validator(mode="after")
    def _check_radio_mark(self) -> CompareRequest:
        if self.radio_mode == "fixed_power_eirp":
            if self.radio_mark_id is None or not self.radio_mark_id.strip():
                raise ValueError("radio_mark_id is required when radio_mode='fixed_power_eirp'")
        elif self.radio_mark_id is not None:
            raise ValueError("radio_mark_id is only allowed when radio_mode='fixed_power_eirp'")
        return self


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed: Seed = 42
    contributor: str = Field("local-desk-ui", pattern=r"^[A-Za-z0-9._-]{1,64}$")


# -------------------------------------------------------------- response models
class _Out(BaseModel):
    model_config = ConfigDict(extra="allow")


class HealthOut(_Out):
    status: Literal["ok", "degraded"]
    git_sha: str
    git_head: str
    validation_passed: bool
    validation_checks_passed: int
    validation_checks_total: int
    validation_failures: list[str]
    catalog_sha256: str | None
    wise_calibration_sha256: str | None
    # v0.1.2: live provenance of the AllWISE control sample (read from the verified files)
    n_controls: int | None
    n_calibration: int | None
    n_withheld: int | None
    calibration_data_tier: str | None
    fits_gate2_sha256: str | None
    fits_gate2_data_tier: str | None
    # v0.2.2b: the promoted unsmoothed unWISE W3 fresh-split gate (None until a survey pins
    # it). n_controls = fresh sample size; n_calibration / n_withheld = stars evaluated.
    unwise_gate_sha256: str | None
    unwise_gate_data_tier: str | None
    unwise_n_controls: int | None
    unwise_n_calibration: int | None
    unwise_n_withheld: int | None
    # v0.2.1b: the promoted Gaia DR3 background-field extension (None until a survey pins one)
    background_survey_id: str | None
    background_summary_sha256: str | None
    background_summary_data_tier: str | None
    background_summary_code_git_sha: str | None
    n_background_stars: int | None
    n_suspected_unmatched_primary: int | None
    # v0.2.1c (ruling v0.2.1-R5): the pinned pointing-correction overlay and its state in
    # the promoted background summary (None until a survey pins one)
    pointing_corrections_path: str | None
    pointing_corrections_sha256: str | None
    n_corrected_pointings: int | None
    n_uncorrected_flipped_cones: int | None
    # v0.2.3: the promoted large-N W3 centroid false-alarm campaign at the frozen Gate #1
    # floor (None until a survey pins it); large_n_false_alarm_3sigma is the withheld
    # 3-sigma count with its exact 95% interval.
    large_n_control_sha256: str | None
    large_n_control_data_tier: str | None
    large_n_n_controls: int | None
    large_n_false_alarm_3sigma: dict | None
    # v0.3.0e: the pinned Gaia DR4 astrometric audit overlay (None until a survey pins it).
    # gaia_dr4_mirror_status is "dual_mirror_verified" or "single_mirror".
    gaia_dr4_overlay_path: str | None = None
    gaia_dr4_overlay_sha256: str | None = None
    gaia_dr4_overlay_data_tier: str | None = None
    gaia_dr4_decision: str | None = None
    gaia_dr4_mirror_status: str | None = None
    # v0.4.0b-prep: active recovery tier for fixed_power_eirp (illustrative_calibration
    # while unpinned under ideal_radiometer; reproduced_archive once blinded stratified
    # injection-recovery is promoted).
    fixed_power_recovery_tier: str = "illustrative_calibration"
    # v0.4.1: concise summary of the promoted blinded BL-692 HI-line recovery artifact.
    fixed_power_recovery_summary: dict | None = None
    # v0.5.0b: promoted Parkes UWL pathfinder sensitivity ledger & COSMIC Phase-0 gate status.
    parkes_uwl_survey_id: str | None = None
    parkes_uwl_catalog_sha256: str | None = None
    parkes_uwl_ledger_sha256: str | None = None
    parkes_uwl_data_tier: str | None = None
    parkes_uwl_n_targets: int | None = None
    cosmic_ingest_gate_status: str | None = None
    receipt_schema_version: int
    read_only: bool
    # v0.2.3 public-host contract: the seeds this server answers (None = any valid seed)
    # and whether the seed-42 caches were filled at startup.
    allowed_seeds: list[int] | None
    prewarmed: bool
    version: str  # fermi_desk.__version__ (single source: pyproject.toml)


class RegistryOut(_Out):
    parameters: list[dict]
    hypotheses: dict[str, list[dict]]
    surveys: list[dict]
    radio_marks: list[dict] = Field(default_factory=list)


class CompareOut(_Out):
    request: dict
    cached: bool
    headline_policy: str
    headline_log10_bf: float | None
    headline_exclusion_notes: list[dict]
    multi_survey_radio: dict | None = None
    receipt: dict


class QueueOut(_Out):
    queue_path: str
    tier1_archival: list[dict]
    tier0_compute: list[dict]
    # v0.3.0c typed surface (every earlier key above is unchanged)
    schema_version: str
    as_of_commit: str
    generated_at_utc: str | None
    contract_source: Literal["prebuilt_board", "live"]


class BoardOut(_Out):
    # The board's own "schema" key passes through as an extra field: declaring it here
    # would shadow a pydantic attribute.
    as_of_commit: str
    generated_at_utc: str
    source: Literal["prebuilt", "live"]
    missions: list[dict]
    jobs: list[dict]
    ledger: list[dict]
    counts: dict


class RunOut(_Out):
    job: dict
    output_json: dict
    output_sha256: str
    output_path: str


class ReplayOut(_Out):
    job_id: str
    rng_seed: int
    recorded_sha256: str
    replayed_sha256: str
    match: bool
    code_git_sha: str


class RunsOut(_Out):
    runs: list[dict]
    limit: int


# ----------------------------------------------------------------- app factory
ADVERSARY_CITATIONS = {
    "bl692_pointing_headers": [
        "Enriquez et al. 2017, ApJ 849, 104 (arXiv:1709.03491; GBT L-band filterbank headers)",
        "Isaacson et al. 2017, PASP 129, 054501 (Table 1 -10 deg sign-flip erratum)",
        "data/calibrations/bl692_fixed_power_recovery.json (v0.4.0 reproduced_archive pointing_header_audit)",
    ],
    "duplicate_pointings": [
        "Enriquez et al. 2017, ApJ 849, 104 (BL 692 pointings)",
        "Wlodarczyk-Sroka, Garrett & Siemion 2020, MNRAS 498, 5720 (GBT L-band FWHM 8.4')",
    ],
    "pointing_overlap": [
        "SPEC.md Sec. 2 invariant 4 (strict non-double-counting) and v0.2 roadmap item 1 "
        "(union_targets_by_pointing; keep_first forbidden)",
        "Wlodarczyk-Sroka, Garrett & Siemion 2020, MNRAS 498, 5720 (background stars in BL beams)",
    ],
    "scaling_symmetry_2d_vs_3d": ["SPEC.md Sec. 2 invariant 5 (explicit 2D vs 3D geometry)"],
    "local_approximation": ["SPEC.md v0.2 roadmap item 2 (finite-Galaxy disk, R_gal = 15 kpc)"],
    "illustrative_tier_quarantine": ["SPEC.md Sec. 2 invariant 6 (data provenance tagging)"],
}
ADVERSARY_CLAIM_FILES = {
    "hip1692_distance_revision": "data/adversary_claims/hip_1692.yaml",
    "hephaistos_blend_anchors": "data/adversary_claims/hephaistos_candidates_d_e.yaml",
    "catalog_dec_sign_audit": "data/adversary_claims/isaacson_2017_dec_sign_flip.yaml",
    "cosmic_table3_integrity": "data/adversary_claims/cosmic_table3.yaml",
}


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def create_app(
    root: Path | None = None,
    *,
    queue_path: Path | None = None,
    queue_out_dir: Path | None = None,
    runs_dir: Path | None = None,
    board_path: Path | None = None,
    static_dir: Path | None = None,
    compare_n_mc: int = 20000,
    compare_n_importance: int = 16384,
    lookback_grid_points: int = 16,
    ir_n_trials: int = 40,
    adversary_n_mc: int = 4000,
    seed_jobs: Sequence[JobDefinition] | None = None,
    read_only: bool = False,
    allowed_seeds: Sequence[int] | None = None,
    compare_cold_limit: int | None = None,
) -> FastAPI:
    """Build the desk app. Every path defaults inside the project root.

    ``read_only=True`` (for any non-loopback deployment) refuses the two endpoints that
    execute engine code synchronously, /api/queue/{job_id}/run and /replay, with HTTP 403.
    Since v0.2.3 it also (a) answers only ``allowed_seeds`` (default ``(42,)``) on
    /api/compare, /api/infrared/drilldown and /api/adversary, HTTP 400 otherwise; (b)
    refuses ``marginalize_lookback`` together with ``union_targets_by_pointing`` (~17 min
    uncached) with HTTP 400; (c) opens the queue database read-only and never creates,
    migrates or seeds it (HTTP 503 when it was not pre-seeded). With ``read_only=False``
    every valid seed is answered unless ``allowed_seeds`` restricts them.

    v0.3.3: /api/compare looks its cache up under a normalised key, computes one uncached
    key once however many requests ask for it, and runs at most ``compare_cold_limit``
    uncached computations at a time (default ``$FERMI_DESK_COMPARE_COLD_LIMIT`` or 2; a
    further cold key is HTTP 503 with ``Retry-After``). Every response carries
    ``SECURITY_HEADERS``, and a read-only server serves no /docs, /redoc or /openapi.json.
    """
    allowed = resolve_allowed_seeds(allowed_seeds, read_only)
    cold_limit = resolve_compare_cold_limit(compare_cold_limit)
    graph: FactorGraph = load_factor_graph(root)
    root = graph.root
    queue_path = queue_path or root / "runs" / "queue.sqlite"
    queue_out_dir = queue_out_dir or queue_path.parent / "queue"
    runs_dir = runs_dir or root / "runs"
    board_path = board_path or queue_path.parent / board_ledger.BOARD_NAME
    jobs = tuple(seed_jobs) if seed_jobs is not None else JOB_DEFINITIONS
    ir_survey = next(s for s in graph.surveys.values() if s.channel == "infrared")
    radio_survey = next(
        s
        for s in graph.surveys.values()
        if s.channel == "radio" and not s.is_pointing_extension and not s.opt_in_only
    )

    app = FastAPI(
        title="Fermi Paradox Constraint Desk",
        version=__version__,
        description="Offline read / replay API over the verified fermi-desk engine.",
        # A public host serves no interactive docs: their pages load scripts from a CDN.
        docs_url=None if read_only else "/docs",
        redoc_url=None if read_only else "/redoc",
        openapi_url=None if read_only else "/openapi.json",
    )

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(DEV_ORIGINS),
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )

    @app.exception_handler(FermiDeskError)
    async def _domain_error(_: Request, exc: FermiDeskError) -> JSONResponse:
        return JSONResponse(
            status_code=422, content={"error": type(exc).__name__, "detail": str(exc)}
        )

    # ------------------------------------------------------- runtime provenance
    def runtime_git() -> tuple[str, str]:
        """``(git_sha, git_head)`` this server reports (ruling v0.2.3-R6).

        The only caller of ``git_state(..., allow_env_fallback=True)``: in a container
        without ``.git`` the served provenance is the commit declared at build time through
        ``$FERMI_DESK_GIT_SHA``. Nothing outside this module honours that variable.
        """
        return git_state(root, allow_env_fallback=True)

    def served(rec: dict) -> dict:
        """Stamp a payload computed for serving with the runtime provenance.

        The engine's receipts are strictly git-backed and say ``unknown`` in a git-less
        container. Only that placeholder is replaced, and only by a valid declared commit;
        a ``dirty`` tree or a real commit id reported by git is never overwritten, and
        ``results_sha256`` (which hashes the numerical results only) is unaffected.
        """
        if rec.get("git_sha") == "unknown":
            git_sha, git_head = runtime_git()
            return {**rec, "git_sha": git_sha, "git_head": git_head}
        return rec

    # ------------------------------------------------------------- cached cores
    @lru_cache(maxsize=4)
    def validation(sha: str) -> dict:
        res = run_validation(root)
        return {
            "passed": all(r.ok for r in res),
            "n_ok": sum(r.ok for r in res),
            "n": len(res),
            "failures": [f"{r.name}: {r.detail}" for r in res if not r.ok],
        }

    @lru_cache(maxsize=4)
    def provenance(sha: str) -> dict:
        """Control-sample provenance from the verified files (None fields if unavailable)."""
        out: dict = dict.fromkeys(
            (
                "n_controls",
                "n_calibration",
                "n_withheld",
                "calibration_data_tier",
                "fits_gate2_sha256",
                "fits_gate2_data_tier",
                "unwise_gate_sha256",
                "unwise_gate_data_tier",
                "unwise_n_controls",
                "unwise_n_calibration",
                "unwise_n_withheld",
                "background_survey_id",
                "background_summary_sha256",
                "background_summary_data_tier",
                "background_summary_code_git_sha",
                "n_background_stars",
                "n_suspected_unmatched_primary",
                "pointing_corrections_path",
                "pointing_corrections_sha256",
                "n_corrected_pointings",
                "n_uncorrected_flipped_cones",
                "large_n_control_sha256",
                "large_n_control_data_tier",
                "large_n_n_controls",
                "large_n_false_alarm_3sigma",
                "gaia_dr4_overlay_path",
                "gaia_dr4_overlay_sha256",
                "gaia_dr4_overlay_data_tier",
                "gaia_dr4_decision",
                "gaia_dr4_mirror_status",
                "parkes_uwl_survey_id",
                "parkes_uwl_catalog_sha256",
                "parkes_uwl_ledger_sha256",
                "parkes_uwl_data_tier",
                "parkes_uwl_n_targets",
                "cosmic_ingest_gate_status",
            )
        )
        out["fixed_power_recovery_tier"] = "illustrative_calibration"
        out["fixed_power_recovery_summary"] = None
        parkes_sv = next(
            (
                s
                for s in graph.surveys.values()
                if s.channel == "radio" and s.opt_in_only and s.sensitivity_ledger_path is not None
            ),
            None,
        )
        if parkes_sv is not None:
            try:
                loaded_led = load_sensitivity_ledger(parkes_sv, root)
            except (FermiDeskError, FileNotFoundError, KeyError, ValueError):
                loaded_led = None
            if loaded_led is not None:
                out.update(
                    parkes_uwl_survey_id=parkes_sv.id,
                    parkes_uwl_catalog_sha256=parkes_sv.catalog_sha256,
                    parkes_uwl_ledger_sha256=loaded_led.file_sha256,
                    parkes_uwl_data_tier=parkes_sv.data_tier,
                    parkes_uwl_n_targets=parkes_sv.n_targets,
                )
        try:
            cosmic_claim = load_cosmic_table3_claim(root)
        except (FermiDeskError, FileNotFoundError, KeyError, ValueError):
            cosmic_claim = None
        if cosmic_claim is not None:
            out["cosmic_ingest_gate_status"] = cosmic_claim.record.ingest_gate_status
        try:
            fp_rec = load_fixed_power_recovery(radio_survey, root)
        except (FermiDeskError, FileNotFoundError, KeyError, ValueError):
            fp_rec = None  # validation (health.validation_failures) reports the reason
        if fp_rec is not None:
            rec_fp = fp_rec.record
            out["fixed_power_recovery_tier"] = rec_fp.data_tier
            out["fixed_power_recovery_summary"] = {
                "n_recovered": sum(s.n_recovered for s in rec_fp.strata),
                "n_injected": sum(s.n_injected for s in rec_fp.strata),
                "n_decoy_false_positives": rec_fp.zero_injection_decoys.n_false_positives,
                "n_decoys": rec_fp.zero_injection_decoys.n_decoys,
                "n_observed": sum(1 for t in rec_fp.target_stratum if t != "unobserved"),
                "n_targets": len(rec_fp.target_stratum),
                "artifact_sha256": fp_rec.file_sha256,
            }
        try:  # verified on load: pin, < 5 MB, schema, mirror verification, recomputation
            gaia = gaia_dr4_cached(sha)
        except (FermiDeskError, FileNotFoundError, KeyError, ValueError):
            gaia = {"promoted": False}  # validation (health.validation_failures) says why
        if gaia["promoted"]:
            out.update(
                gaia_dr4_overlay_path=gaia["provenance"]["path"],
                gaia_dr4_overlay_sha256=gaia["provenance"]["file_sha256"],
                gaia_dr4_overlay_data_tier=gaia["data_tier"],
                gaia_dr4_decision=gaia["decision"]["outcome"],
                gaia_dr4_mirror_status=gaia["mirror_verification"]["status"],
            )
        try:  # the background field is verified on load (pin, schema, offline recomputation)
            field = background_field.load_background_field(graph)
        except (FermiDeskError, FileNotFoundError, KeyError, ValueError):
            field = None  # validation (health.validation_failures) reports the reason
        if field is not None:
            out.update(
                background_survey_id=field.survey_id,
                background_summary_sha256=field.file_sha256,
                background_summary_data_tier=field.record.data_tier,
                background_summary_code_git_sha=field.record.code_git_sha,
                n_background_stars=field.shells.n_stars,
                n_suspected_unmatched_primary=(
                    field.record.dedup_audit.n_suspected_unmatched_primary
                ),
            )
            pc = field.pointing_corrections()
            if pc["pointing_corrections_path"] is not None:
                out.update(
                    pointing_corrections_path=pc["pointing_corrections_path"],
                    pointing_corrections_sha256=pc["pointing_corrections_sha256"],
                    n_corrected_pointings=pc["n_corrected_pointings"],
                    n_uncorrected_flipped_cones=pc["n_uncorrected_pointings"],
                )
        try:
            cal = load_sigma_sys_calibration(ir_survey, root)
            gate = load_fits_gate2(ir_survey, root)
        except (FermiDeskError, FileNotFoundError, KeyError, ValueError):
            return out  # validation (health.validation_failures) reports the reason
        if cal is not None:
            ctl = cal.record.controls
            out.update(
                n_controls=cal.record.n_controls,
                n_calibration=sum(c.split == "calibration" for c in ctl),
                n_withheld=sum(c.split == "withheld" for c in ctl),
                calibration_data_tier=cal.record.data_tier,
            )
        if gate is not None:
            out.update(
                fits_gate2_sha256=gate.file_sha256, fits_gate2_data_tier=gate.record.data_tier
            )
        try:  # verified on load: pin, schema, zero-leakage ordering, offline recomputation
            unwise = load_unwise_gate(ir_survey, root)
        except (FermiDeskError, FileNotFoundError, KeyError, ValueError):
            unwise = None  # validation (health.validation_failures) reports the reason
        if unwise is not None:
            out.update(
                unwise_gate_sha256=unwise.file_sha256,
                unwise_gate_data_tier=unwise.record.data_tier,
                unwise_n_controls=len(unwise.record.sample.controls),
                unwise_n_calibration=unwise.record.n_calibration,
                unwise_n_withheld=unwise.record.n_withheld,
            )
        try:  # verified on load: pin, schema, disjointness, offline recomputation
            large_n = load_large_n(ir_survey, root)
        except (FermiDeskError, FileNotFoundError, KeyError, ValueError):
            large_n = None  # validation (health.validation_failures) reports the reason
        if large_n is not None:
            s3 = large_n.record.evaluation["floors"]["locked_gate1"]["screen"]["3"]
            out.update(
                large_n_control_sha256=large_n.file_sha256,
                large_n_control_data_tier=large_n.record.data_tier,
                large_n_n_controls=large_n.record.n_withheld,
                large_n_false_alarm_3sigma={
                    k: s3[k]
                    for k in (
                        "n_flagged",
                        "n_stars",
                        "rate",
                        "clopper_pearson_95",
                        "nominal_false_alarm",
                    )
                },
            )
        return out

    def compare_key(req: CompareRequest) -> str:
        """Canonical cache key: requests that run the same computation share one entry.

        ``disk_profile`` is applied to ``finite_disk_3d`` only, so it is reset for every
        other geometry; ``radio_mark_id`` is included only when ``radio_mode ==
        "fixed_power_eirp"`` (leaving earlier cache keys untouched); ``radio_survey_ids``
        is sorted/deduplicated and omitted when ``None`` or equal to ``[radio_survey.id]``
        so default single-survey requests share one cache entry; ``channels`` are
        already in canonical order (request validator).
        """
        doc = req.model_dump()
        if req.geometry_mode != FINITE_DISK:
            doc["disk_profile"] = "uniform"
        if req.radio_mode != "fixed_power_eirp":
            doc.pop("radio_mark_id", None)
        surveys_sel = doc.get("radio_survey_ids")
        if surveys_sel is None or list(surveys_sel) == [radio_survey.id]:
            doc.pop("radio_survey_ids", None)
        else:
            doc["radio_survey_ids"] = sorted(dict.fromkeys(surveys_sel))
        return json.dumps(doc, sort_keys=True, separators=(",", ":"))

    def compare_compute(key: str) -> dict:
        req = CompareRequest.model_validate_json(key)
        cfg = RunConfig(
            geometry=req.geometry_mode,
            radio_mode=req.radio_mode,
            radio_mark_id=req.radio_mark_id,
            radio_survey_ids=(
                tuple(req.radio_survey_ids) if req.radio_survey_ids is not None else None
            ),
            seed=req.seed,
            channels=tuple(req.channels),
            condition_on_earth_unreached=req.condition_on_earth_unreached,
            n_mc=compare_n_mc,
            headline_pair=PAIR,
            ir_pair=IR_PAIR if "infrared" in req.channels else None,
            include_illustrative_in_headline=req.include_illustrative,
            disk_profile=req.disk_profile if req.geometry_mode == FINITE_DISK else "uniform",
            marginalize_lookback=req.marginalize_lookback,
            lookback_grid_points=lookback_grid_points,
            n_importance=compare_n_importance,
            pointing_merge_policy=req.pointing_merge_policy,
        )
        rec = run_comparison(graph, cfg)
        rec["results_sha256"] = results_digest(rec)
        for h in rec["results"]["hypotheses"].values():
            v = h["parameters"].get("expansion_speed_c", {}).get("value")
            if h.get("expansion") and v:
                if req.geometry_mode == FINITE_DISK:
                    # No infinite-disk limit: origins are confined to R <= R_gal.
                    h["expansion"]["t_valid_gyr"] = None
                    h["expansion"]["t_valid_kyr"] = None
                    h["expansion"]["local_validity_criterion"] = (
                        "finite Galactic disk (origins confined to R <= R_gal): valid at any "
                        "v_exp * T"
                    )
                    continue
                t = LOCAL_VALIDITY_KPC / (v * C_KPC_PER_GYR)
                h["expansion"]["t_valid_gyr"] = t
                h["expansion"]["t_valid_kyr"] = t * 1e6
                h["expansion"]["local_validity_criterion"] = (
                    f"v_exp * T <= {LOCAL_VALIDITY_KPC:g} kpc (infinite-disk approximation)"
                )
        return json_safe(served(rec))

    compare_lock = threading.Lock()
    compare_cache: OrderedDict[tuple[str, str], dict] = OrderedDict()
    compare_flights: dict[tuple[str, str], _CompareFlight] = {}
    compare_slots = threading.BoundedSemaphore(cold_limit)

    def compare_cached(sha: str, key: str) -> tuple[dict, bool]:
        """``(receipt, cache_hit)`` for one normalised key.

        A cache hit returns at once and never touches the cold-compute semaphore. An
        uncached key is computed by the first request that asks for it (single flight);
        requests for the same key that arrive meanwhile wait for that one result. A new
        cold key that finds every slot taken is refused with HTTP 503 and ``Retry-After``.
        """
        k = (sha, key)
        with compare_lock:
            if k in compare_cache:
                compare_cache.move_to_end(k)
                return compare_cache[k], True
            flight = compare_flights.get(k)
            leader = flight is None
            if leader:
                if not compare_slots.acquire(blocking=False):
                    raise HTTPException(
                        status_code=503,
                        detail={
                            "error": "compare_busy",
                            "message": (
                                f"This host is already running {cold_limit} uncached "
                                "comparison(s), its limit. Retry in about "
                                f"{COMPARE_RETRY_AFTER_S} seconds, or run the comparison "
                                "locally with `uv run fermi-desk compare`."
                            ),
                            "cold_compute_limit": cold_limit,
                            "retry_after_s": COMPARE_RETRY_AFTER_S,
                        },
                        headers={"Retry-After": str(COMPARE_RETRY_AFTER_S)},
                    )
                flight = compare_flights[k] = _CompareFlight()
        if not leader:
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            assert flight.result is not None
            return flight.result, False
        try:
            rec = compare_compute(key)
            with compare_lock:
                compare_cache[k] = rec
                while len(compare_cache) > COMPARE_CACHE_SIZE:
                    compare_cache.popitem(last=False)
            flight.result = rec
            return rec, False
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with compare_lock:
                compare_flights.pop(k, None)
            compare_slots.release()
            flight.done.set()

    @lru_cache(maxsize=8)
    def ir_cached(sha: str, seed: int) -> dict:
        from fermi_desk.inference.ir_drilldown import run_ir_drilldown

        rec = run_ir_drilldown(graph, seed=seed, pair=IR_PAIR, n_trials=ir_n_trials)
        return json_safe(served(rec))

    @lru_cache(maxsize=8)
    def adversary_cached(sha: str, seed: int) -> dict:
        from fermi_desk.adversary.checks import run_adversary

        rec = run_adversary(graph, seed=seed, pair=PAIR, n_mc=adversary_n_mc)
        for f in rec["results"]["findings"]:
            cites = list(ADVERSARY_CITATIONS.get(f["check"], []))
            claim = ADVERSARY_CLAIM_FILES.get(f["check"])
            if claim:
                cites += yaml.safe_load((root / claim).read_text("utf-8")).get("citations", [])
            f["citations"] = cites
            f["repro_command"] = f"uv run fermi-desk adversary run --seed {seed}"
        return json_safe(served(rec))

    @lru_cache(maxsize=2)
    def background_cached(sha: str) -> dict:
        """Background-field extension block of the radio drill-down (v0.2.1b).

        Built only from the SHA-256-pinned artifact, which is re-verified on load. Star
        counts and de-duplication are reproduced_archive; every EIG / P(no detection)
        carries its illustrative input in ``data_tiers`` and is never a verified bound.
        """
        field = background_field.load_background_field(graph)
        if field is None:
            return {
                "promoted": False,
                "reason": (
                    "no survey pins a background summary; run "
                    "scripts/fetch_wlodarczyk_sroka_288k.py --fetch, then --promote-from"
                ),
            }
        job = next(
            (j for j in (*jobs, *JOB_DEFINITIONS) if j.job_id == runners.BACKGROUND_JOB_ID), None
        )
        assert job is not None
        ev = runners.background_extension_evidence(graph, job.parameters)
        assert ev is not None
        return json_safe(
            {
                "promoted": True,
                "provenance": field.summary(),
                "validation_detail": field.detail,
                "shells": background_field.shell_summary(field),
                "attenuation": background_field.attenuation_summary(graph, field),
                "pointing_centre_audit": background_field.pointing_centre_audit(graph, field),
                "suspected_unmatched_primary": [
                    r.model_dump() for r in field.record.dedup_audit.suspected_unmatched_primary
                ],
                "eig": ev,
                "bounds": background_field.bounds_table(ev["realized"]),
                "correlation_assumption": radio.SHELL_CORRELATION_ASSUMPTION,
                "commands": {
                    "report": "uv run fermi-desk background-field",
                    "merged_physical": (
                        "uv run fermi-desk compare --geometry thin_disk_2d --radio-mode "
                        "distance_scaled_eirp --pointing-merge-policy union_targets_by_pointing "
                        "--seed 42"
                    ),
                    "validate": "uv run fermi-desk validate",
                },
            }
        )

    @lru_cache(maxsize=2)
    def large_n_cached(sha: str) -> dict | None:
        """Realized-vs-predicted evidence of the WISE control-fields job (None until pinned)."""
        job = next(
            (j for j in (*jobs, *JOB_DEFINITIONS) if j.job_id == runners.CONTROL_FIELDS_JOB_ID),
            None,
        )
        assert job is not None
        ev = runners.control_fields_evidence(graph, job.parameters)
        return None if ev is None else json_safe(ev)

    @lru_cache(maxsize=2)
    def gaia_dr4_cached(sha: str) -> dict:
        """Read-only Gaia DR4 audit summary (v0.3.0e), from the pinned, re-verified overlay.

        Seed-independent and prewarmed: the overlay is parsed and fully re-verified once
        (pin, < 5 MB, strict schema, mirror verification, offline recomputation), never per
        request. Every 64-bit Gaia id is the decimal string the overlay stores.
        """
        summary = runners.gaia_dr4_audit_summary(graph)
        if summary is None:
            return {
                "promoted": False,
                "reason": (
                    "no survey pins a Gaia DR4 overlay "
                    "(scripts/run_gaia_dr4_bl692_audit.py --fetch, --verify-mirror, then "
                    "--promote-from; pinning is a reviewed Methods-Lane step)"
                ),
            }
        return json_safe({"promoted": True, **summary})

    @lru_cache(maxsize=2)
    def radio_cached(sha: str) -> dict:
        from fermi_desk.adversary.checks import (
            audit_duplicate_pointings,
            audit_hip1692_distance_revision,
        )

        df = pd.read_csv(root / radio_survey.catalog_path)
        f_min = radio.min_detectable_flux(radiometer(radio_survey))
        eirp = radio.min_detectable_eirp(df["dist_pc"].to_numpy(float) * u.pc, f_min)
        cols = ["target_name", "ra_deg", "dec_deg", "dist_pc", "dist_source", "dist_legacy_pc"]
        targets = df[[*cols, "eirp_revision_factor"]].copy()
        targets["eirp_min_w"] = eirp.to_value(u.W)
        hip = audit_hip1692_distance_revision(graph, PAIR, seed=42, n_mc=adversary_n_mc)
        dup = audit_duplicate_pointings(graph)
        registered_radio_surveys: list[dict[str, Any]] = []
        parkes_uwl_pathfinder: dict[str, Any] | None = None
        radio_list = sorted(
            (
                s
                for s in graph.surveys.values()
                if s.channel == "radio" and not s.is_pointing_extension
            ),
            key=lambda s: (s.opt_in_only, s.id),
        )
        for sv in radio_list:
            fp_rec = load_fixed_power_recovery(sv, root)
            fp_tier = fp_rec.record.data_tier if fp_rec is not None else "illustrative_calibration"
            entry: dict[str, Any] = {
                "survey_id": sv.id,
                "name": sv.name,
                "data_tier": sv.data_tier,
                "opt_in_only": bool(sv.opt_in_only),
                "pointing_group_id": sv.pointing_group_id,
                "frequency_ghz": list(sv.frequency_ghz) if sv.frequency_ghz else None,
                "catalog_path": sv.catalog_path,
                "catalog_sha256": sv.catalog_sha256,
                "n_targets": sv.n_targets,
                "sensitivity_ledger_path": sv.sensitivity_ledger_path,
                "sensitivity_ledger_sha256": sv.sensitivity_ledger_sha256,
                "fixed_power_recovery_tier": fp_tier,
                "fixed_power_verified_eligible": bool(
                    fp_rec is not None and fp_rec.record.data_tier == "reproduced_archive"
                ),
                "citations": list(sv.citations),
            }
            if sv.sensitivity_ledger_path is not None:
                loaded_led = load_sensitivity_ledger(sv, root)
                if loaded_led is not None:
                    union = radio.deduplicate_multi_survey_targets(
                        [loaded_led.beam_ledger],
                        domain_quarantine_max_pc=sv.domain_quarantine_max_pc,
                    )
                    prov_u = union.provenance
                    entry["ledger_summary"] = {
                        "file_sha256": loaded_led.file_sha256,
                        "content_sha256": loaded_led.record.content_sha256,
                        "data_tier": loaded_led.record.data_tier,
                        "code_git_sha": loaded_led.record.code_git_sha,
                        "n_beams": len(loaded_led.record.rows),
                        "n_target_beam_links": len(loaded_led.record.target_beam_links),
                        "n_unique_physical_stars": prov_u.n_unique_physical_stars,
                        "n_multi_epoch_collapses": prov_u.n_multi_epoch_collapses,
                        "n_shared_session_collapses": prov_u.n_shared_session_collapses,
                        "n_quarantined_extragalactic": prov_u.n_quarantined_extragalactic,
                    }
            if sv.catalog_provenance_path is not None:
                prov_path = root / sv.catalog_provenance_path
                if prov_path.is_file():
                    prov_doc = json.loads(prov_path.read_text(encoding="utf-8"))
                    if "table1_counts" in prov_doc:
                        entry["table1_counts"] = prov_doc["table1_counts"]
                    if "excluded_corrupt_targets" in prov_doc:
                        entry["excluded_corrupt_targets"] = prov_doc["excluded_corrupt_targets"]
                    if "bl692_overlap" in prov_doc:
                        entry["bl692_overlap"] = prov_doc["bl692_overlap"]
                    if "physics_integrity" in prov_doc:
                        entry["physics_integrity"] = prov_doc["physics_integrity"]
            registered_radio_surveys.append(entry)
            if (
                sv.opt_in_only
                and sv.sensitivity_ledger_path is not None
                and parkes_uwl_pathfinder is None
            ):
                parkes_uwl_pathfinder = {
                    **entry,
                    "fixed_power_tier_note": (
                        "Parkes UWL enters flat_probability as published_catalog, and enters "
                        "fixed_power_eirp strictly as illustrative_calibration (held out of "
                        "verified_channels_only headlines per v0.5.0-R4 / v0.2.3-R7 until a "
                        "blinded Parkes cadence injection-recovery artifact is promoted)."
                    ),
                }

        cosmic_phase0_gate: dict[str, Any] | None = None
        try:
            cosmic_claim = load_cosmic_table3_claim(root)
        except (FermiDeskError, FileNotFoundError, KeyError, ValueError):
            cosmic_claim = None
        if cosmic_claim is not None:
            cr = cosmic_claim.record
            cosmic_phase0_gate = {
                "claim_id": cr.id,
                "pointing_group_id": cr.pointing_group_id,
                "ingest_gate_status": cr.ingest_gate_status,
                "data_tier": cr.data_tier,
                "claim_sha256": cosmic_claim.sha256,
                "survey_reference": cr.survey_reference,
                "citations": list(cr.citations),
                "flux_eirp_anchor": cr.flux_eirp_consistency_anchor.model_dump(),
                "extragalactic_anomaly": cr.extragalactic_distance_anomaly.model_dump(),
                "invariants": cr.commensal_ingest_invariants.model_dump(),
            }

        return json_safe(
            {
                "survey_id": radio_survey.id,
                "data_tier": radio_survey.data_tier,
                "catalog_sha256": radio_survey.catalog_sha256,
                "f_min_w_m2": float(f_min.to_value(u.W / u.m**2)),
                "beam_fwhm_arcmin": dup.details["beam_fwhm_arcmin"],
                "n_targets": len(targets),
                "targets": targets.to_dict(orient="records"),
                "hip1692_audit": {"status": hip.status, "summary": hip.summary, **hip.details},
                "hip1692_citations": yaml.safe_load(
                    (root / ADVERSARY_CLAIM_FILES["hip1692_distance_revision"]).read_text("utf-8")
                ).get("citations", []),
                "beam_sharing_pairs": dup.details["beam_sharing_pairs"],
                "beam_sharing_interpretation": dup.details["interpretation"],
                "background_field": background_cached(sha),
                "registered_radio_surveys": registered_radio_surveys,
                "parkes_uwl_pathfinder": parkes_uwl_pathfinder,
                "cosmic_phase0_gate": cosmic_phase0_gate,
            }
        )

    def sha() -> str:
        return runtime_git()[0]

    def writable() -> None:
        # Runs before the job lookup, so a read-only server reveals nothing about job state.
        if read_only:
            raise HTTPException(status_code=403, detail=READ_ONLY_DETAIL)

    def check_seed(seed: int, local_command: str) -> None:
        """HTTP 400 for a seed outside the allowlist (cache-bound public hosting)."""
        if allowed is not None and seed not in allowed:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "seed_not_allowed",
                    "message": (
                        f"seed {seed} is not served by this host; allowed seeds: "
                        f"{list(allowed)}. Other seeds would start an uncached Monte Carlo "
                        f"run on the server: run them locally instead with `{local_command}`."
                    ),
                    "requested_seed": seed,
                    "allowed_seeds": list(allowed),
                    "local_cli": local_command,
                },
            )

    def store() -> JobStore:
        if read_only:
            # Zero writes: an existing database is opened with SQLite mode=ro; it is never
            # created, migrated or seeded here, so it may sit on a read-only volume.
            try:
                return JobStore(queue_path, read_only=True)
            except QueueUnavailableError as exc:
                raise HTTPException(
                    status_code=503,
                    detail={"error": "queue_not_preseeded", "message": str(exc)},
                ) from exc
        s = JobStore(queue_path)
        if not s.list():
            s.seed(graph, jobs)
        else:
            # Record a Tier-1 job completed by its promoted, pinned artifact (a no-op once
            # recorded).
            s.sync_archival_completions(graph, jobs)
        return s

    # ---------------------------------------------- v0.3 typed job contract and board
    def served_commit(as_of_commit: str) -> str:
        """A git-less container's ``unknown`` becomes the commit declared at build time.

        The board is stamped strictly git-backed when it is built (ruling v0.2.3-R6), so an
        image carries ``unknown``; like every other served payload, only that placeholder is
        replaced here, and only by a valid declared commit.
        """
        return runtime_git()[0] if as_of_commit == "unknown" else as_of_commit

    def job_contracts() -> tuple[dict[str, dict], dict]:
        """Per-job typed v0.3 fields and the snapshot they come from. Reads only.

        A read-only server uses the prebuilt board when there is one, so the queue it lists
        and the contract it states come from the same rebuild. Otherwise the mission
        registry and the ledger are read from the tree, in memory.
        """
        board = board_ledger.read_board(board_path) if read_only else None
        if board is not None:
            commit = served_commit(board["as_of_commit"])
            keys = board_ledger.job_contract("", "0_compute", None, None, commit).keys()
            contracts = {
                job["job_id"]: {**{k: job.get(k) for k in keys}, "as_of_commit": commit}
                for job in board["jobs"]
            }
            return contracts, {
                "as_of_commit": commit,
                "generated_at_utc": board["generated_at_utc"],
                "contract_source": "prebuilt_board",
            }
        snapshot = board_ledger.load_snapshot(root)
        commit = runtime_git()[0]
        contracts = {
            job.job_id: board_ledger.job_contract(
                job.job_id,
                job.tier,
                snapshot.missions.get(job.job_id),
                snapshot.states.get(job.job_id),
                commit,
            )
            for job in jobs
        }
        return contracts, {
            "as_of_commit": commit,
            "generated_at_utc": None,
            "contract_source": "live",
        }

    def contract_for(contracts: dict[str, dict], row: dict, commit: str) -> dict:
        found = contracts.get(row["job_id"])
        if found is not None:
            return found
        return board_ledger.job_contract(row["job_id"], row["tier"], None, None, commit)

    # ------------------------------------------------------------------ routes
    @app.get("/api/health", response_model=HealthOut)
    def health() -> dict:
        git_sha, git_head = runtime_git()
        v = validation(git_sha)
        cal_sha = (ir_survey.infrared.sigma_sys_calibration_sha256) if ir_survey.infrared else None
        return {
            "status": "ok" if v["passed"] else "degraded",
            "git_sha": git_sha,
            "git_head": git_head,
            "validation_passed": v["passed"],
            "validation_checks_passed": v["n_ok"],
            "validation_checks_total": v["n"],
            "validation_failures": v["failures"],
            "catalog_sha256": radio_survey.catalog_sha256,
            "wise_calibration_sha256": cal_sha,
            **provenance(git_sha),
            "receipt_schema_version": RECEIPT_SCHEMA_VERSION,
            "read_only": read_only,
            "allowed_seeds": None if allowed is None else list(allowed),
            "prewarmed": bool(app.state.prewarmed),
            "version": __version__,
        }

    @app.get("/api/registry", response_model=RegistryOut)
    def registry() -> dict:
        groups: dict[str, list[dict]] = {"tier_1": [], "tier_2": [], "tier_3": []}
        for h in sorted(graph.hypotheses.values(), key=lambda h: h.id):
            d = h.model_dump()
            d["is_quarantined"] = h.is_quarantined
            d["empirical_score"] = None if h.is_quarantined else "scored via /api/compare"
            groups[f"tier_{h.tier}"].append(d)
        surveys = []
        for s in graph.surveys.values():
            d = s.model_dump()
            if s.infrared is not None:  # the 15-point bracket is large and illustrative
                d["infrared"]["n_calibrations"] = len(s.infrared.calibrations)
            surveys.append(d)
        drift_range = (
            list(radio_survey.radio_sensitivity.drift_rate_range_hz_s)
            if radio_survey.radio_sensitivity
            and radio_survey.radio_sensitivity.drift_rate_range_hz_s is not None
            else None
        )
        radio_marks = [
            {
                "id": m.id,
                "name": m.name,
                "summary": m.summary,
                "beacon_eirp_w": m.beacon_eirp_w,
                "rest_frequency_mhz": m.rest_frequency_mhz,
                "frequency_frame": m.frequency_frame,
                "intrinsic_drift_hz_s": m.intrinsic_drift_hz_s,
                "polarization": m.polarization,
                "illumination": m.illumination,
                "signal_class_sha256": m.signal_class_sha256,
                "applies_to": list(m.applies_to),
                "null_interval_bounds": m.null_interval_bounds.model_dump(),
                "drift_rate_range_hz_s": drift_range,
                "citations": list(m.citations),
            }
            for m in sorted(graph.radio_marks.values(), key=lambda m: (m.beacon_eirp_w, m.id))
        ]
        return json_safe(
            {
                "parameters": [p.model_dump() for p in graph.registry.parameters],
                "hypotheses": groups,
                "surveys": surveys,
                "radio_marks": radio_marks,
            }
        )

    @app.post("/api/compare", response_model=CompareOut)
    def compare(req: CompareRequest) -> dict:
        if req.radio_mark_id is not None and req.radio_mark_id not in graph.radio_marks:
            raise SchemaValidationError(
                f"Unknown radio_mark_id {req.radio_mark_id!r}; known marks: "
                f"{sorted(graph.radio_marks)}"
            )
        if req.radio_survey_ids is not None:
            known_radio = sorted(s.id for s in graph.surveys.values() if s.channel == "radio")
            selected_surveys = []
            for sid in req.radio_survey_ids:
                sv = graph.surveys.get(sid)
                if sv is None or sv.channel != "radio":
                    raise SchemaValidationError(
                        f"Unknown radio survey {sid!r}; known radio surveys: {known_radio}"
                    )
                selected_surveys.append(sv)
            seen_pgs: dict[str, str] = {}
            for sv in selected_surveys:
                if sv.pointing_group_id in seen_pgs:
                    raise DoubleCountingError(
                        f"Duplicate pointing_group_id {sv.pointing_group_id!r} across "
                        f"selected radio surveys {seen_pgs[sv.pointing_group_id]!r} and "
                        f"{sv.id!r}"
                    )
                seen_pgs[sv.pointing_group_id] = sv.id
            resolve_pointing_groups(selected_surveys, policy=req.pointing_merge_policy)

        mark_flag = f" --radio-mark {req.radio_mark_id}" if req.radio_mark_id else ""
        surveys_flag = (
            f" --radio-surveys {','.join(req.radio_survey_ids)}"
            if req.radio_survey_ids is not None and list(req.radio_survey_ids) != [radio_survey.id]
            else ""
        )
        local = (
            f"uv run fermi-desk compare --geometry {req.geometry_mode} --radio-mode "
            f"{req.radio_mode}{mark_flag}{surveys_flag} --seed {req.seed}"
        )
        check_seed(req.seed, local)
        if (
            read_only
            and req.marginalize_lookback
            and req.pointing_merge_policy == UNION_TARGETS_BY_POINTING
        ):
            # ~17 minutes uncached: one such request would occupy a public worker.
            local += " --marginalize-lookback --pointing-merge-policy union_targets_by_pointing"
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "heavy_request_refused",
                    "message": (
                        "marginalize_lookback together with pointing_merge_policy="
                        "union_targets_by_pointing takes about 17 minutes uncached and is not "
                        f"served by a read-only host. Run it locally with `{local}`."
                    ),
                    "local_cli": local,
                },
            )
        rec, cached = compare_cached(sha(), compare_key(req))
        req_echo = req.model_dump()
        if req.radio_mode != "fixed_power_eirp":
            req_echo.pop("radio_mark_id", None)
        if req.radio_survey_ids is None:
            req_echo.pop("radio_survey_ids", None)
        return {
            "request": req_echo,
            "cached": cached,
            "headline_policy": rec["headline_policy"],
            "headline_log10_bf": rec["headline_log10_bf"],
            "headline_exclusion_notes": rec["headline_exclusion_notes"],
            "multi_survey_radio": rec["results"].get("multi_survey_radio"),
            "receipt": rec,
        }

    @app.get("/api/radio/drilldown")
    def radio_drilldown() -> dict:
        return radio_cached(sha())

    @app.get("/api/radio/gaia-dr4")
    def radio_gaia_dr4() -> dict:
        """v0.3.0e: the Gaia DR4 astrometric audit of the 692 primaries (read-only)."""
        return gaia_dr4_cached(sha())

    @app.get("/api/infrared/drilldown")
    def infrared_drilldown(seed: Annotated[int, Query(ge=0, le=MAX_SEED)] = 42) -> dict:
        check_seed(seed, f"uv run fermi-desk ir-drilldown --seed {seed}")
        return ir_cached(sha(), seed)

    @app.get("/api/adversary")
    def adversary(seed: Annotated[int, Query(ge=0, le=MAX_SEED)] = 42) -> dict:
        check_seed(seed, f"uv run fermi-desk adversary run --seed {seed}")
        return adversary_cached(sha(), seed)

    @app.get("/api/queue", response_model=QueueOut)
    def queue() -> dict:
        s = store()
        try:
            arch, comp = s.list_archival(), s.list_compute()
        finally:
            s.close()
        cal = load_sigma_sys_calibration(ir_survey, root)
        evidence = None
        if cal is not None:
            from fermi_desk.inference.ir_drilldown import LINKED_ARCHIVAL_JOB, small_sample_bounds

            evidence = {LINKED_ARCHIVAL_JOB: small_sample_bounds(cal.summary())}
        large_n = large_n_cached(sha())
        if large_n is not None:
            # v0.2.3a: the promoted large-N campaign completes the job. The Gate #1 bounds
            # above keep their keys; the realized outcome is added beside them.
            key = runners.CONTROL_FIELDS_JOB_ID
            evidence = {
                **(evidence or {}),
                key: {**((evidence or {}).get(key) or {}), "large_n_control_campaign": large_n},
            }
        bg = background_cached(sha())
        if bg["promoted"]:
            ev = bg["eig"]
            evidence = {
                **(evidence or {}),
                runners.BACKGROUND_JOB_ID: {
                    "kind": "background_field_eig",
                    "linked_archival_job": runners.BACKGROUND_JOB_ID,
                    "statement": ev["statement"],
                    "tier_note": ev["tier_note"],
                    "summary_path": ev["summary_path"],
                    "summary_sha256": ev["summary_sha256"],
                    "summary_data_tier": ev["summary_data_tier"],
                    "summary_code_git_sha": ev["summary_code_git_sha"],
                    "n_background_stars": ev["n_background_stars"],
                    "comparison": ev["comparison"],
                    "scope": ev["scope"],
                },
            }
        gaia = gaia_dr4_cached(sha())
        if gaia["promoted"]:
            # v0.3.0e: the realized decision, control and dual-mirror parity of the completed
            # Methods-Lane audit; the registered 0-bit prediction above is kept.
            from fermi_desk.inference.gaia_dr4_summary import queue_evidence

            evidence = {
                **(evidence or {}),
                runners.GAIA_DR4_AUDIT_JOB_ID: json_safe(queue_evidence(gaia)),
            }
        contracts, meta = job_contracts()
        t1 = []
        for r in arch:
            script = r["archival_script"] or ""
            runnable = script.startswith("scripts/")
            t1.append(
                {
                    **_job_core(r),
                    **contract_for(contracts, r, meta["as_of_commit"]),
                    "utility_score": r["utility_bits_per_hour"],
                    "eig_prior": json.loads(r["eig_prior_json"]),
                    "eig_basis": r["eig_basis"],
                    "eig_details": json.loads(r["eig_details_json"]),
                    "archival_script": r["archival_script"],
                    "commands": {
                        "claim": f"uv run fermi-desk queue claim {r['job_id']} --by <name>",
                        "script": (
                            # Offline rehearsal only: the live fetch needs an explicit --fetch.
                            f"uv run python {script} --dry-run"
                            if r["job_id"]
                            in (
                                runners.BACKGROUND_JOB_ID,
                                runners.CONTROL_FIELDS_JOB_ID,
                                runners.CROWDING_JOB_ID,
                                runners.GAIA_DR4_AUDIT_JOB_ID,
                                runners.FIXED_POWER_RECOVERY_JOB_ID,
                            )
                            else f"uv run python {script}"
                        )
                        if runnable
                        else None,
                        # Offline report of a completed archival job (None otherwise).
                        "report": bg["commands"]["report"]
                        if r["job_id"] == runners.BACKGROUND_JOB_ID and bg["promoted"]
                        else large_n["commands"]["report"]
                        if r["job_id"] == runners.CONTROL_FIELDS_JOB_ID and large_n is not None
                        else gaia["commands"]["report"]
                        if r["job_id"] == runners.GAIA_DR4_AUDIT_JOB_ID and gaia["promoted"]
                        else None,
                    },
                    "linked_evidence": (evidence or {}).get(r["job_id"]),
                }
            )
        t0 = [
            {
                **_job_core(r),
                **contract_for(contracts, r, meta["as_of_commit"]),
                "diagnostic_priority": r["diagnostic_priority"],
                "diagnostic_impact": r["diagnostic_impact"],
                "eig_note": "Tier-0 compute adds no sky photons: EIG = 0.0 bits by construction",
                "commands": {
                    "claim": f"uv run fermi-desk queue claim {r['job_id']} --by <name>",
                    "run": f"uv run fermi-desk queue run {r['job_id']} --seed 42",
                    "replay": f"uv run fermi-desk queue replay {r['job_id']}",
                },
            }
            for r in comp
        ]
        return json_safe(
            {
                "queue_path": _rel(queue_path, root),
                "tier1_archival": t1,
                "tier0_compute": t0,
                "schema_version": QUEUE_SCHEMA_VERSION,
                **meta,
            }
        )

    @app.get("/api/board", response_model=BoardOut)
    def board() -> dict:
        """The materialised board: missions, queue jobs and ledger records (v0.3.0c).

        Serves ``runs/board.json`` exactly as ``fermi-desk queue rebuild`` wrote it. Never
        writes: a read-only server without a prebuilt board answers HTTP 503; a read-write
        one assembles the same document in memory from the tree and the queue.
        """
        doc = board_ledger.read_board(board_path)
        if doc is None:
            if read_only:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "error": "board_not_prebuilt",
                        "message": (
                            f"{board_path.name} does not exist and a read-only server never "
                            "builds it: run `uv run fermi-desk queue rebuild` where runs/ is "
                            "writable (image build or a local shell), then serve it read-only"
                        ),
                    },
                )
            snapshot = board_ledger.load_snapshot(root)
            s = store()
            try:
                rows = s.list()
            finally:
                s.close()
            git_sha, git_head = runtime_git()
            gaia = gaia_dr4_cached(sha())
            artifact_evidence = {}
            if gaia["promoted"]:
                from fermi_desk.inference.gaia_dr4_summary import queue_evidence

                artifact_evidence[runners.GAIA_DR4_AUDIT_JOB_ID] = queue_evidence(gaia)
            doc = board_ledger.build_board(
                snapshot,
                rows,
                as_of_commit=git_sha,
                as_of_head=git_head,
                generated_at_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                artifact_evidence=artifact_evidence,
            )
            return json_safe({**doc, "source": "live", "queue_consistent": None})
        meta = board_ledger.queue_meta(queue_path)
        consistent = meta is not None and all(
            meta.get(key) == doc.get(key) for key in ("as_of_commit", "generated_at_utc")
        )
        commit = served_commit(doc["as_of_commit"])
        return json_safe(
            {
                **doc,
                "as_of_commit": commit,
                "as_of_commit_built": doc["as_of_commit"],
                "missions": [{**m, "as_of_commit": commit} for m in doc["missions"]],
                "jobs": [{**j, "as_of_commit": commit} for j in doc["jobs"]],
                "source": "prebuilt",
                # True when queue.sqlite was written by the same rebuild as this board.
                "queue_consistent": consistent,
            }
        )

    def _require_job(s: JobStore, job_id: str) -> dict:
        if not JOB_ID_RE.match(job_id):
            raise HTTPException(status_code=404, detail="unknown job id")
        row = s.get(job_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"unknown job {job_id!r}")
        return row

    @app.post("/api/queue/{job_id}/run", response_model=RunOut, dependencies=[Depends(writable)])
    def queue_run(job_id: str, req: RunRequest | None = None) -> dict:
        req = req or RunRequest()
        s = store()
        try:
            row = _require_job(s, job_id)
            if row["tier"] != "0_compute":
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": "tier1_archival_refused",
                        "message": (
                            f"{job_id} is a Tier-1 archival job (live archive data); the desk "
                            "never runs it. Run its opt-in script from a terminal instead."
                        ),
                        "archival_script": row["archival_script"],
                    },
                )
            if row["status"] in ("completed", "rejected"):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": f"job_{row['status']}",
                        "message": f"{job_id} is {row['status']}; use /replay to verify it",
                        "output_sha256": row["output_sha256"],
                    },
                )
            if row["status"] == "open":
                s.claim(job_id, req.contributor)
            try:
                out = s.run(graph, job_id, req.seed, queue_out_dir)
            except QueueStateError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            job = s.require(job_id)
        finally:
            s.close()
        return json_safe(
            {
                "job": _job_core(job) | {"claimed_by": job["claimed_by"]},
                "output_json": {k: out[k] for k in ("job_id", "parameters", "rng_seed", "results")},
                "output_sha256": out["output_sha256"],
                "output_path": _rel(Path(out["output_path"]), root),
            }
        )

    @app.post(
        "/api/queue/{job_id}/replay", response_model=ReplayOut, dependencies=[Depends(writable)]
    )
    def queue_replay(job_id: str) -> dict:
        s = store()
        try:
            row = _require_job(s, job_id)
            if row["tier"] != "0_compute":
                raise HTTPException(status_code=400, detail="Tier-1 archival jobs have no replay")
            if row["status"] != "completed":
                raise HTTPException(status_code=409, detail=f"{job_id} has no completed run")
            out = s.replay(graph, job_id, queue_out_dir, raise_on_mismatch=False)
        finally:
            s.close()
        return {
            "job_id": job_id,
            "rng_seed": out["rng_seed"],
            "recorded_sha256": out["recorded_output_sha256"],
            "replayed_sha256": out["output_sha256"],
            "match": bool(out["matches_recorded"]),
            "code_git_sha": sha(),
        }

    @app.get("/api/runs", response_model=RunsOut)
    def runs() -> dict:
        return json_safe({"runs": list_runs(runs_dir, root), "limit": RUNS_FEED_LIMIT})

    # ----------------------------------------------------------------- prewarm
    # The seed every warm-up uses: 42 when the server answers it, else its first allowed seed.
    warm_seed = PREWARM_SEED if allowed is None or PREWARM_SEED in allowed else allowed[0]
    targets: list[tuple[str, Callable[[], object]]] = [
        ("health", health),
        ("compare:thin_disk_2d", lambda: compare(CompareRequest(seed=warm_seed))),
        (
            "compare:finite_disk_3d",
            lambda: compare(CompareRequest(geometry_mode="finite_disk_3d", seed=warm_seed)),
        ),
        ("radio_drilldown", radio_drilldown),
        # v0.3.0e: the 4 MB Gaia DR4 overlay is parsed and re-verified once, at start-up.
        ("gaia_dr4_audit", radio_gaia_dr4),
        ("infrared_drilldown", lambda: infrared_drilldown(warm_seed)),
        ("adversary", lambda: adversary(warm_seed)),
        # v0.2.3b: the queue's linked evidence (Gate #1 bounds, large-N campaign, background
        # EIG) is seed-independent; warming it makes the first Action Queue visit a cache hit.
        ("queue", queue),
        # v0.3.0c: the board is a file read (or, read-write, an in-memory assembly).
        ("board", board),
    ]
    app.state.prewarm_targets = targets
    app.state.prewarm_seed = warm_seed
    app.state.prewarmed = False
    app.state.prewarm_seconds = {}
    app.state.prewarm_unavailable = {}
    app.state.allowed_seeds = allowed
    app.state.compare_cold_limit = cold_limit

    # ------------------------------------------------------------ static bundle
    if static_dir is not None and (static_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="web")
    else:

        @app.get("/", include_in_schema=False)
        def index() -> dict:
            return {
                "message": "fermi-desk API is running; build the UI with `npm run build` in web/ "
                "and serve with --static-dir web/dist",
                "docs": "/docs",
            }

    return app


def _job_core(r: dict) -> dict:
    return {
        "job_id": r["job_id"],
        "tier": r["tier"],
        "title": r["title"],
        "status": r["status"],
        "expected_eig_bits": r["expected_eig_bits"],
        "est_cpu_seconds": r["est_cpu_seconds"],
        "est_reviewer_minutes": r["est_reviewer_minutes"],
        "source": r["source"],
        "rng_seed": r["rng_seed"],
        "code_git_sha": r["code_git_sha"],
        "output_sha256": r["output_sha256"],
        "completed_at": r["completed_at"],
        "parameters": json.loads(r["parameters_json"]),
    }


def list_runs(runs_dir: Path, root: Path, limit: int = RUNS_FEED_LIMIT) -> list[dict]:
    """Newest-first summaries of JSON receipts under ``runs_dir`` (never follows symlinks)."""
    if not runs_dir.is_dir():
        return []
    files = [
        p
        for p in runs_dir.rglob("*.json")
        if p.is_file()
        and not p.is_symlink()
        and not (p.parent == runs_dir and p.name in RUNS_FEED_EXCLUDED_NAMES)
        and p.relative_to(runs_dir).parts[0] not in RUNS_FEED_EXCLUDED_DIRS
    ]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for p in files[:limit]:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict):
            continue
        kind = d.get("kind") or (
            "compare" if "headline_policy" in d or "geometry_mode" in d else None
        )
        if kind in ("run", "replay"):
            kind = f"queue_{kind}"
        out.append(
            {
                "path": _rel(p, root),
                "kind": kind or "unknown",
                "run_id": d.get("run_id") or d.get("job_id") or p.stem,
                "created_at": d.get("created_at_utc")
                or d.get("written_at")
                or d.get("generated_at_utc")
                or (d.get("query_window_utc") or [None])[-1],
                "git_sha": d.get("git_sha") or d.get("code_git_sha"),
                "rng_seed": d.get("rng_seed"),
                "sha256": d.get("results_sha256") or d.get("output_sha256"),
                "sha256_kind": "results_sha256" if d.get("results_sha256") else "output_sha256",
                "headline_policy": d.get("headline_policy"),
                "headline_log10_bf": d.get("headline_log10_bf"),
                "data_tier": d.get("data_tier"),
                "geometry_mode": d.get("geometry_mode"),
                "radio_mode": d.get("radio_mode"),
            }
        )
    return out
