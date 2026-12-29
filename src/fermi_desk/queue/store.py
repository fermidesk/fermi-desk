"""SQLite BOED job queue: registered jobs, EIG-ranked listing, claims, runs, replays.

Schema follows SPEC.md Sec. 4.4 (job_id, tier, title, target_module,
parameters_json, expected_eig_bits + prior, est_cpu_seconds,
est_reviewer_minutes, status, code_git_sha, rng_seed, output_sha256,
created_at) plus claim / replay bookkeeping in an ``executions`` table.

Milestone 2.5: Tier-0 compute jobs keep ``expected_eig_bits = 0`` exactly (they add
no sky photons) and instead carry ``diagnostic_impact`` (what model uncertainty or
validity boundary the job resolves, computed from its parameters) and
``diagnostic_priority`` (rank among compute jobs, 1 = first). Tier-1 archival jobs
are ranked by EIG bits per hour and carry neither diagnostic field.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from fermi_desk.errors import QueueStateError, QueueUnavailableError, ReplayMismatchError
from fermi_desk.inference.eig import utility_bits_per_hour
from fermi_desk.inference.engine import canonical_sha256, git_state
from fermi_desk.queue import runners
from fermi_desk.registry import FactorGraph

PAIR = ["frequent_slow_expanders", "rare_fast_expanders"]
ALL_CHANNELS = ["radio", "infrared", "solar_system"]


@dataclass(frozen=True)
class JobDefinition:
    job_id: str
    tier: str  # 0_compute | 1_archival
    title: str
    target_module: str
    parameters: dict
    est_cpu_seconds: float
    est_reviewer_minutes: float
    source: str  # where the job comes from (SPEC section / milestone brief)
    archival_script: str | None = None
    notes: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)
    # Tier-0 only: rank among compute jobs (1 = resolve first). Tier-0 jobs carry no
    # observational EIG, so they are ranked by what model-validity question they settle.
    diagnostic_priority: int | None = None
    # v0.3.0c: the job is a registered mission (data/missions/<job_id>/spec.json). A
    # compute-grid mission leaves ``parameters`` empty: they are derived from the frozen
    # spec when the job is seeded (``job_parameters``), so the spec is their only source.
    mission: bool = False


JOB_DEFINITIONS: tuple[JobDefinition, ...] = (
    JobDefinition(
        job_id="wlodarczyk_sroka_288k_background_extension",
        tier="1_archival",
        title=(
            "Condition on the background-field null inside the BL L-band beams "
            "(Wlodarczyk-Sroka 2020 method)"
        ),
        target_module="fermi_desk.models.radio",
        parameters={
            "pair": PAIR,
            "geometry": "thin_disk_2d",
            "radio_mode": "distance_scaled_eirp",
            "shell_table": "data/queue/wlodarczyk_sroka_2020_gbt_shells.yaml",
            "lowest_eirp_w": 1.0e10,
            "n_quantiles": 64,
            "n_directions": 8,
        },
        est_cpu_seconds=600.0,
        est_reviewer_minutes=180.0,
        source="SPEC.md Sec. 5 (Milestone 2)",
        archival_script="scripts/fetch_wlodarczyk_sroka_288k.py",
        notes=(
            "Shares pointing_group_id bl_gbt_lband_2017 with BL 692: enters only through "
            "union_targets_by_pointing (v0.2.1). The script reproduces the Wlodarczyk-Sroka "
            "2020 method with Gaia DR3 cones on the 692 Enriquez 2017 pointings (not their "
            "288,315-star catalogue, which covers 1,327 Price 2020 pointings with Gaia DR2). "
            "Executed live in v0.2.1b: the job is completed by the SHA-256-pinned artifact "
            "data/catalogs/bl_gbt_lband_background_summary.json; expected_eig_bits stays the "
            "registered synthetic-proxy prediction and the realized value is linked evidence."
        ),
    ),
    JobDefinition(
        job_id="wise_independent_control_fields",
        tier="1_archival",
        title="Measure WISE W3 false-positive / centroid floor on independent control stars",
        target_module="fermi_desk.models.hephaistos",
        parameters={"ir_survey": "hephaistos_wise_mid_ir", "n_control_stars": 200000},
        est_cpu_seconds=3600.0,
        est_reviewer_minutes=240.0,
        source="SPEC.md Sec. 5 (Milestone 2)",
        archival_script="scripts/run_wise_large_n_controls.py",
        notes=(
            "Gate #1 (scripts/run_wise_control_experiment.py, 154 controls) measured the floor "
            "and saw 0/77 withheld false alarms. Executed at large N in v0.2.3a "
            "(scripts/run_wise_large_n_controls.py): the job is completed by the SHA-256-pinned "
            "artifact data/calibrations/wise_large_n_false_alarm.json; expected_eig_bits stays "
            "the registered prediction for 200,000 control stars and the realized outcome is "
            "linked evidence."
        ),
    ),
    JobDefinition(
        job_id="hephaistos_blend_recovery_grid",
        tier="0_compute",
        title="WISE centroid vs. image-level blend-recovery grid (separation x flux fraction)",
        target_module="fermi_desk.models.hephaistos",
        parameters={
            "separations_arcsec": [0.5, 1.0, 2.0, 3.0, 4.0, 6.0],
            "flux_fractions": [0.1, 0.3, 0.5, 0.7, 0.9],
            "n_trials": 40,
            "snr": 12.5,
            "psf_fwhm_arcsec": 6.5,
            "sigma_sys_arcsec": 0.5,
        },
        est_cpu_seconds=10.0,
        est_reviewer_minutes=20.0,
        source="docs/MILESTONE_2.md B3 (registered jobs table)",
        diagnostic_priority=2,
    ),
    JobDefinition(
        job_id="disk_scale_height_sweep",
        tier="0_compute",
        title="Thick-disk scale-height sweep of the benchmark Bayes factor",
        target_module="fermi_desk.models.expansion",
        parameters={
            "pair": PAIR,
            "scale_heights_pc": [100.0, 200.0, 300.0, 500.0, 1000.0],
            "radio_mode": "flat_probability",
            "channels": ALL_CHANNELS,
            "n_mc": 4000,
        },
        est_cpu_seconds=30.0,
        est_reviewer_minutes=15.0,
        source="docs/MILESTONE_2.md B3 (registered jobs table)",
        diagnostic_priority=3,
    ),
    JobDefinition(
        job_id="eirp_luminosity_function_sweep",
        tier="0_compute",
        title="Transmitter EIRP luminosity-function sweep (distance_scaled_eirp radio)",
        target_module="fermi_desk.models.radio",
        parameters={
            "pair": PAIR,
            "geometry": "thin_disk_2d",
            "medians_w": [1e11, 1e12, 1e13, 1e14, 1e15],
            "sigmas_dex": [0.5, 1.0, 2.0],
            "n_mc": 2000,
        },
        # v0.1.1: ~4 min per full-parameter run (and again per replay) was measured
        # during Milestone 3 verification; the original 30 s registration was stale.
        est_cpu_seconds=240.0,
        est_reviewer_minutes=15.0,
        source="docs/MILESTONE_2.md B3 (registered jobs table)",
        diagnostic_priority=4,
    ),
    JobDefinition(
        job_id="lookback_window_t_sweep",
        tier="0_compute",
        title="Lookback-window T sweep (50 kyr - 10 Myr), 2D and 3D, benchmark pair",
        target_module="fermi_desk.models.expansion",
        parameters={
            "pair": PAIR,
            "t_min_gyr": 5.0e-5,
            "t_max_gyr": 1.0e-2,
            "n_points": 12,
            "geometries": ["thin_disk_2d", "thick_disk_3d"],
            "radio_mode": "flat_probability",
            "channels": ALL_CHANNELS,
            "n_mc": 4000,
        },
        est_cpu_seconds=120.0,
        est_reviewer_minutes=15.0,
        source="docs/MILESTONE_2.md B3 (planning-specified 6th job)",
        diagnostic_priority=1,
    ),
    # ------------------------------------------------ v0.3 pilot missions (Data Lane)
    JobDefinition(
        job_id=runners.PRIOR_GRID_JOB_ID,
        tier="0_compute",
        title=(
            "Finite-disk prior-sensitivity grid of the verified headline "
            "(R_gal x disk profile x T prior)"
        ),
        target_module="fermi_desk.models.expansion",
        parameters={},  # derived from data/missions/<job_id>/spec.json (mission=True)
        # Measured on a desktop CPU (v0.3.0c): 30-47 s per cell, 372 s for the 10 cells of
        # one pass. The mission is a run plus a replay (the recovery control): about twice.
        est_cpu_seconds=380.0,
        est_reviewer_minutes=15.0,
        source="docs/V0_3_SPEC.md Sec. 7 (Pilot Mission 1; data/missions/)",
        notes=(
            "The $0 offline onboarding mission of the v0.3 Data Lane. Its parameters are the "
            "frozen Phase-0 spec; a submission is validated against that spec byte for byte."
        ),
        diagnostic_priority=5,
        mission=True,
    ),
    JobDefinition(
        job_id=runners.CROWDING_JOB_ID,
        tier="1_archival",
        title=(
            "W3 centroid false-alarm control at low Galactic latitude "
            "(10 deg < |b| < 30 deg) under the frozen Gate #1 floor"
        ),
        target_module="fermi_desk.models.wise_large_n",
        # n_control_stars is the mission's star cap (6 cones x 24 stars); `fermi-desk
        # validate` checks it against the frozen spec.
        parameters={"ir_survey": "hephaistos_wise_mid_ir", "n_control_stars": 144},
        est_cpu_seconds=900.0,
        est_reviewer_minutes=240.0,
        source="docs/V0_3_SPEC.md Sec. 7 (Pilot Mission 2; data/missions/)",
        # v0.3.0d: the opt-in runner. `--dry-run` is offline; `--fetch` (contributor) and
        # `--verify-requery` (verifier) query the pinned archives under the Section 5.2
        # rate-limit discipline. The queue itself never runs it.
        archival_script="scripts/run_wise_low_latitude.py",
        notes=(
            "Witnessed Tier-1 Data-Lane mission: the cones are drawn by a drand quicknet round "
            "at least 30 minutes after the frozen spec reached main. Never run by the queue; "
            "a contributor record never closes it (ruling v0.3.0-P6). expected_eig_bits = "
            "0.0019 bits is the registered illustrative I(C;K) formula of ruling v0.2.3-R4 "
            "evaluated at n = 144 (the mission's star cap): information about which "
            "illustrative_calibration false-positive bracket holds, not a forecast of what the "
            "low-latitude false-alarm rate will teach. est_cpu_seconds is a planning estimate, "
            "not a measured dry run."
        ),
        mission=True,
    ),
    JobDefinition(
        job_id=runners.GAIA_DR4_AUDIT_JOB_ID,
        tier="1_archival",
        title=(
            "Gaia DR4 astrometric audit of the 692 Breakthrough Listen primaries "
            "(identity, parallax distance and EIRP ratio against the locked baseline)"
        ),
        target_module="fermi_desk.models.gaia_dr4_audit",
        # `fermi-desk validate` checks both values against the frozen spec.
        parameters={"survey": "bl_enriquez_2017_692", "n_targets": 692},
        est_cpu_seconds=1800.0,
        est_reviewer_minutes=180.0,
        source="SPEC.md Sec. 4.6 (v0.3.0e-prep, Pilot Mission 3; data/missions/)",
        # The opt-in runner. `--dry-run` is offline; `--fetch`, `--verify-mirror` and
        # `--promote-from` are run by a maintainer. The queue itself never runs it.
        archival_script="scripts/run_gaia_dr4_bl692_audit.py",
        notes=(
            "Tier-1 Methods-Lane audit of a fixed locked catalog: no cone is drawn, so there "
            "is no witnessed assignment (assignment_status not_applicable), no claim and no "
            "Data-Lane record. Completed only by its promoted, SHA-256-pinned overlay "
            "(data/catalogs/bl_692_gaia_dr4_overlay.json, pinned in v0.3.0e by "
            "data/surveys/bl_enriquez_2017_692.yaml): `queue seed` records the overlay's file "
            "SHA-256 and code_git_sha once the full offline verification passes, and the "
            "realized decision and dual-mirror parity are served as linked evidence "
            "(`fermi-desk gaia-dr4-audit`). expected_eig_bits = 0 because no prior over "
            "DR3 -> DR4 parallax revisions is registered; it is kept as registered, not a "
            "forecast that nothing changes. est_cpu_seconds is a planning estimate of the "
            "rate-limited fetch, not a measured run."
        ),
        mission=True,
    ),
    JobDefinition(
        job_id=runners.FIXED_POWER_RECOVERY_JOB_ID,
        tier="1_archival",
        title=(
            "Blinded, stratified fixed-power cadence injection-recovery audit of the "
            "692 Breakthrough Listen primaries (1420.405752 MHz HI topocentric frame)"
        ),
        target_module="fermi_desk.models.radio",
        parameters={
            "survey": "bl_enriquez_2017_692",
            "n_targets": 692,
            "marks": ["beacon_1e13_w", "beacon_1e15_w", "beacon_1e17_w"],
        },
        est_cpu_seconds=7200.0,
        est_reviewer_minutes=240.0,
        source="SPEC.md Sec. 4.3 (v0.4.0b-prep, bl692_fixed_power_recovery_audit; data/missions/)",
        archival_script="scripts/run_bl692_recovery_audit.py",
        notes=(
            "Tier-1 Methods-Lane cadence injection-recovery audit on the locked 692-star BL "
            "catalog: shifts 1420.405752 MHz (SSB) into each observation's topocentric frame, "
            "stratifies by per-pointing HI-line noise and EIRP ratio, checks the zero-drift "
            "veto and zero-injection decoys, and uses a post-freeze drand round for its "
            "injection manifest. Completed only when data/calibrations/bl692_fixed_power_recovery.json "
            "is promoted and pinned on bl_enriquez_2017_692.yaml (v0.4.0b)."
        ),
        mission=True,
    ),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    tier TEXT NOT NULL CHECK (tier IN ('0_compute', '1_archival')),
    title TEXT NOT NULL,
    target_module TEXT NOT NULL,
    parameters_json TEXT NOT NULL,
    expected_eig_bits REAL NOT NULL,
    eig_prior_json TEXT NOT NULL,
    eig_basis TEXT NOT NULL,
    eig_details_json TEXT NOT NULL,
    est_cpu_seconds REAL NOT NULL,
    est_reviewer_minutes REAL NOT NULL,
    utility_bits_per_hour REAL NOT NULL,
    diagnostic_impact TEXT,
    diagnostic_priority INTEGER,
    status TEXT NOT NULL CHECK (status IN ('open', 'claimed', 'completed', 'rejected')),
    source TEXT NOT NULL,
    archival_script TEXT,
    claimed_by TEXT,
    claimed_at TEXT,
    code_git_sha TEXT,
    rng_seed INTEGER,
    output_sha256 TEXT,
    output_path TEXT,
    rejection_reason TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS executions (
    exec_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    kind TEXT NOT NULL CHECK (kind IN ('run', 'replay')),
    rng_seed INTEGER NOT NULL,
    code_git_sha TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    matches_recorded INTEGER,
    created_at TEXT NOT NULL
);
"""
# Columns added after the first released schema: (name, SQL type). Old databases are
# migrated in place with ALTER TABLE so existing rows keep their status and hashes.
MIGRATED_COLUMNS = (("diagnostic_impact", "TEXT"), ("diagnostic_priority", "INTEGER"))


def _now() -> str:
    return datetime.now(UTC).isoformat()


def job_parameters(graph: FactorGraph, job: JobDefinition) -> dict:
    """The parameters a job is registered and run with.

    Explicit ``parameters`` always win (tests shrink a job that way). A mission-backed job
    that declares none takes them from its frozen spec under ``data/missions/``.
    """
    if job.parameters or not job.mission:
        return dict(job.parameters)
    # Imported here: the mission registry (strict intake schemas) is needed only for
    # mission-backed jobs, and never at import time.
    from fermi_desk.intake.missions import load_mission

    mission = load_mission(graph.root, job.job_id)
    if mission is None:
        raise QueueStateError(
            f"{job.job_id}: no mission spec is registered at data/missions/{job.job_id}/spec.json"
        )
    parameters = mission.queue_parameters()
    if parameters is None:
        raise QueueStateError(f"{job.job_id}: the mission spec freezes no compute_grid")
    return parameters


def compute_job_eig(graph: FactorGraph, job: JobDefinition):
    if job.tier == "0_compute":
        return runners.tier0_eig()
    return runners.ARCHIVAL_EIG[job.job_id](graph, job_parameters(graph, job))


def compute_job_diagnostic(graph: FactorGraph, job: JobDefinition) -> tuple[str | None, int | None]:
    """(diagnostic_impact, diagnostic_priority); both None for Tier-1 archival jobs."""
    if job.tier != "0_compute":
        if job.diagnostic_priority is not None:
            raise QueueStateError(f"{job.job_id}: Tier-1 jobs are ranked by EIG, not priority")
        return None, None
    if job.diagnostic_priority is None or job.diagnostic_priority < 1:
        raise QueueStateError(f"{job.job_id}: Tier-0 job needs diagnostic_priority >= 1")
    if job.job_id not in runners.TIER0_DIAGNOSTICS:
        raise QueueStateError(f"{job.job_id}: Tier-0 job has no diagnostic_impact statement")
    return (
        runners.TIER0_DIAGNOSTICS[job.job_id](graph, job_parameters(graph, job)),
        job.diagnostic_priority,
    )


REBUILD_HINT = (
    "`uv run fermi-desk queue rebuild` resets the local queue (a `completed` or `claimed` "
    "job becomes `open` again; receipts under runs/queue/ are kept), after which you can "
    "claim and run the job again"
)
MISSION_JOB_IDS: frozenset[str] = frozenset(j.job_id for j in JOB_DEFINITIONS if j.mission)


def require_clean_tree_for_mission(root: Path, job_id: str) -> None:
    """Refuse to start a mission run from a modified working tree (v0.3.3 preflight).

    A Data-Lane submission records the exact commit that produced it, so `fermi-desk
    submit` refuses a run whose ``code_git_sha`` is ``dirty``. Checking before the run
    saves the minutes the run would take. Only registered mission jobs are checked, and
    only a tree git reports as modified: the built-in diagnostic jobs, and a directory
    without git, run as before.
    """
    if job_id not in MISSION_JOB_IDS:
        return
    git_sha, _ = git_state(root)
    if git_sha == "dirty":
        raise QueueStateError(
            f"{job_id} is a mission job and the working tree has uncommitted changes "
            "(`git status --short` lists them). A run from a modified tree records "
            "code_git_sha `dirty` and cannot be submitted. Commit or stash the changes, "
            f"then run again. If an earlier run left the job `completed`, {REBUILD_HINT}."
        )


def execute_job(graph: FactorGraph, job_id: str, parameters: Mapping, seed: int) -> dict:
    """Run a Tier-0 job and return its deterministic output payload (with sha256)."""
    if job_id not in runners.TIER0_RUNNERS:
        raise QueueStateError(f"{job_id} has no offline runner (Tier-1 archival job)")
    results = runners.TIER0_RUNNERS[job_id](graph, parameters, seed)
    payload = {
        "job_id": job_id,
        "parameters": dict(parameters),
        "rng_seed": seed,
        "results": results,
    }
    return {**payload, "output_sha256": canonical_sha256(payload)}


PRESEED_HINT = (
    "pre-seed it where the queue is writable (image build or a local shell) with "
    "`uv run fermi-desk queue seed`, then serve it read-only"
)


class JobStore:
    """The SQLite job queue.

    ``read_only=True`` (v0.2.3, public ``serve --read-only`` hosts) opens an EXISTING database
    through the SQLite URI ``mode=ro``: no directory is created, no ``CREATE TABLE`` /
    ``ALTER TABLE`` is issued and nothing is seeded, so the file may live on a read-only
    volume or carry mode ``0444``. A missing, empty or outdated database raises
    ``QueueUnavailableError``; every mutating method raises ``QueueStateError``.
    """

    def __init__(self, path: Path, *, read_only: bool = False) -> None:
        self.path = Path(path)
        self.read_only = read_only
        if read_only:
            self.conn = self._open_read_only()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(jobs)")}
        for name, sql_type in MIGRATED_COLUMNS:
            if name not in have:
                self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {sql_type}")
        self.conn.commit()

    def _open_read_only(self) -> sqlite3.Connection:
        if not self.path.is_file():
            raise QueueUnavailableError(
                f"queue database {self.path.name} does not exist and a read-only server never "
                f"creates it: {PRESEED_HINT}"
            )
        conn = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            have = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
            missing = sorted({name for name, _ in MIGRATED_COLUMNS} - have)
            n_jobs = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] if have else 0
        except sqlite3.DatabaseError as exc:
            conn.close()
            raise QueueUnavailableError(
                f"queue database {self.path.name} is not readable ({exc}): {PRESEED_HINT}"
            ) from exc
        if not have or missing or n_jobs == 0:
            conn.close()
            state = (
                "has no jobs table"
                if not have
                else f"predates this version (missing columns {missing})"
                if missing
                else "holds no jobs"
            )
            raise QueueUnavailableError(
                f"queue database {self.path.name} {state} and a read-only server never "
                f"migrates or seeds it: {PRESEED_HINT}"
            )
        return conn

    def _require_writable(self, action: str) -> None:
        if self.read_only:
            raise QueueStateError(f"queue is open read-only; cannot {action}")

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ seed
    def seed(
        self, graph: FactorGraph, jobs: Iterable[JobDefinition] = JOB_DEFINITIONS
    ) -> list[str]:
        """Register jobs that are not yet present (existing rows keep their status)."""
        self._require_writable("seed jobs")
        inserted = []
        for job in jobs:
            if self.get(job.job_id) is not None:
                # Refresh registration metadata on existing rows (diagnostic fields added in
                # Milestone 2.5; cost estimates revised in v0.1.1; archival script pointer
                # in v0.2.1; title wording in v0.2.1b). The stored EIG is reused for the
                # utility score; status, seeds and output hashes are never touched.
                impact, priority = compute_job_diagnostic(graph, job)
                row = self.get(job.job_id)
                if job.mission and row["status"] == "open":
                    # An untouched mission row follows its frozen spec (a row that was
                    # claimed or run keeps the parameters it was run with).
                    self.conn.execute(
                        "UPDATE jobs SET parameters_json=? WHERE job_id=?",
                        (json.dumps(job_parameters(graph, job), sort_keys=True), job.job_id),
                    )
                self.conn.execute(
                    "UPDATE jobs SET diagnostic_impact=?, diagnostic_priority=?, title=?, source=?, "
                    "archival_script=?, est_cpu_seconds=?, est_reviewer_minutes=?, "
                    "utility_bits_per_hour=? WHERE job_id=?",
                    (
                        impact,
                        priority,
                        job.title,
                        job.source,
                        job.archival_script,
                        job.est_cpu_seconds,
                        job.est_reviewer_minutes,
                        utility_bits_per_hour(
                            self.get(job.job_id)["expected_eig_bits"],
                            job.est_cpu_seconds,
                            job.est_reviewer_minutes,
                        ),
                        job.job_id,
                    ),
                )
                continue
            res = compute_job_eig(graph, job)
            impact, priority = compute_job_diagnostic(graph, job)
            self.conn.execute(
                """INSERT INTO jobs (job_id, tier, title, target_module, parameters_json,
                expected_eig_bits, eig_prior_json, eig_basis, eig_details_json, est_cpu_seconds,
                est_reviewer_minutes, utility_bits_per_hour, diagnostic_impact,
                diagnostic_priority, status, source, archival_script, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',?,?,?)""",
                (
                    job.job_id,
                    job.tier,
                    job.title,
                    job.target_module,
                    json.dumps(job_parameters(graph, job), sort_keys=True),
                    res.bits,
                    json.dumps(res.prior, sort_keys=True),
                    res.basis,
                    json.dumps(res.details, sort_keys=True),
                    job.est_cpu_seconds,
                    job.est_reviewer_minutes,
                    utility_bits_per_hour(res.bits, job.est_cpu_seconds, job.est_reviewer_minutes),
                    impact,
                    priority,
                    job.source,
                    job.archival_script,
                    _now(),
                ),
            )
            inserted.append(job.job_id)
        self.conn.commit()
        self.sync_archival_completions(graph, jobs)
        return inserted

    def sync_archival_completions(
        self, graph: FactorGraph, jobs: Iterable[JobDefinition] = JOB_DEFINITIONS
    ) -> list[str]:
        """Mark Tier-1 archival jobs completed by their promoted, SHA-256-pinned artifact.

        A Tier-1 job is never run by the queue: its opt-in script fetches live data and
        promotes a pinned artifact. When that artifact exists and passes the full offline
        verification, the job's row records it (``output_sha256`` = artifact file hash,
        ``code_git_sha`` = the commit that built it). Non-destructive: only ``open`` or
        ``claimed`` rows move to ``completed`` (a claim keeps its ``claimed_by``); rejected
        rows, existing completions, the registered EIG prediction, seeds of other jobs and
        the ``executions`` log are never touched.
        """
        self._require_writable("record archival completions")
        done = []
        for job in jobs:
            resolver = runners.ARCHIVAL_COMPLETIONS.get(job.job_id)
            row = self.get(job.job_id)
            if resolver is None or row is None or row["status"] not in ("open", "claimed"):
                continue
            evidence = resolver(graph)
            if evidence is None:
                continue
            self.conn.execute(
                """UPDATE jobs SET status='completed', code_git_sha=?, rng_seed=?,
                output_sha256=?, output_path=?, completed_at=? WHERE job_id=?""",
                (
                    evidence["code_git_sha"],
                    evidence["rng_seed"],
                    evidence["output_sha256"],
                    evidence["output_path"],
                    evidence["completed_at"],
                    job.job_id,
                ),
            )
            done.append(job.job_id)
        self.conn.commit()
        return done

    # ---------------------------------------------------------------- reads
    def get(self, job_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def require(self, job_id: str) -> dict:
        row = self.get(job_id)
        if row is None:
            raise QueueStateError(f"unknown job {job_id!r} (run `fermi-desk queue seed`)")
        return row

    def list(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM jobs ORDER BY utility_bits_per_hour DESC, job_id ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_archival(self) -> list[dict]:
        """Tier-1 archival queue, ranked by EIG bits per hour of compute + review."""
        rows = self.conn.execute(
            "SELECT * FROM jobs WHERE tier = '1_archival' "
            "ORDER BY utility_bits_per_hour DESC, job_id ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_compute(self) -> list[dict]:
        """Tier-0 compute queue, ranked by diagnostic priority (1 first)."""
        rows = self.conn.execute(
            "SELECT * FROM jobs WHERE tier = '0_compute' "
            "ORDER BY diagnostic_priority IS NULL, diagnostic_priority ASC, job_id ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def executions(self, job_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM executions WHERE job_id = ? ORDER BY exec_id", (job_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ----------------------------------------------------------- transitions
    def claim(self, job_id: str, by: str) -> None:
        self._require_writable("claim a job")
        row = self.require(job_id)
        if row["status"] != "open":
            raise QueueStateError(f"{job_id} is {row['status']}, only open jobs can be claimed")
        self.conn.execute(
            "UPDATE jobs SET status='claimed', claimed_by=?, claimed_at=? WHERE job_id=?",
            (by, _now(), job_id),
        )
        self.conn.commit()

    def reject(self, job_id: str, reason: str) -> None:
        self._require_writable("reject a job")
        row = self.require(job_id)
        if row["status"] not in ("open", "claimed"):
            raise QueueStateError(f"{job_id} is {row['status']}; cannot reject")
        self.conn.execute(
            "UPDATE jobs SET status='rejected', rejection_reason=? WHERE job_id=?", (reason, job_id)
        )
        self.conn.commit()

    def run(self, graph: FactorGraph, job_id: str, seed: int, out_dir: Path) -> dict:
        self._require_writable("run a job")
        row = self.require(job_id)
        if row["tier"] != "0_compute":
            raise QueueStateError(
                f"{job_id} is Tier-1 archival (live data); run its script instead: "
                f"{row['archival_script']}"
            )
        if row["status"] != "claimed":
            raise QueueStateError(f"{job_id} is {row['status']}; claim it before running")
        require_clean_tree_for_mission(graph.root, job_id)
        out = execute_job(graph, job_id, json.loads(row["parameters_json"]), seed)
        git_sha, git_head = git_state(graph.root)
        path = self._write(out, out_dir, git_sha, git_head, "run")
        self.conn.execute(
            """UPDATE jobs SET status='completed', code_git_sha=?, rng_seed=?, output_sha256=?,
            output_path=?, completed_at=? WHERE job_id=?""",
            (git_sha, seed, out["output_sha256"], path.as_posix(), _now(), job_id),
        )
        self._record(job_id, "run", seed, git_sha, out["output_sha256"], None)
        return {**out, "output_path": path.as_posix(), "code_git_sha": git_sha}

    def replay(
        self, graph: FactorGraph, job_id: str, out_dir: Path, raise_on_mismatch: bool = True
    ) -> dict:
        self._require_writable("replay a job")
        row = self.require(job_id)
        if row["status"] != "completed" or row["output_sha256"] is None:
            raise QueueStateError(f"{job_id} has no completed run to replay")
        seed = int(row["rng_seed"])
        out = execute_job(graph, job_id, json.loads(row["parameters_json"]), seed)
        git_sha, git_head = git_state(graph.root)
        path = self._write(out, out_dir, git_sha, git_head, "replay")
        match = out["output_sha256"] == row["output_sha256"]
        self._record(job_id, "replay", seed, git_sha, out["output_sha256"], match)
        result = {
            **out,
            "output_path": path.as_posix(),
            "recorded_output_sha256": row["output_sha256"],
            "matches_recorded": match,
        }
        if not match and raise_on_mismatch:
            raise ReplayMismatchError(
                f"{job_id}: replay sha {out['output_sha256']} != recorded {row['output_sha256']}"
            )
        return result

    # --------------------------------------------------------------- helpers
    def _record(self, job_id, kind, seed, git_sha, sha, match) -> None:
        self.conn.execute(
            """INSERT INTO executions (job_id, kind, rng_seed, code_git_sha, output_sha256,
            matches_recorded, created_at) VALUES (?,?,?,?,?,?,?)""",
            (job_id, kind, seed, git_sha, sha, None if match is None else int(match), _now()),
        )
        self.conn.commit()

    @staticmethod
    def _write(out: dict, out_dir: Path, git_sha: str, git_head: str, kind: str) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        path = out_dir / f"{out['job_id']}-{kind}-seed{out['rng_seed']}-{stamp}.json"
        doc = {
            **out,
            "kind": kind,
            "code_git_sha": git_sha,
            "git_head": git_head,
            "written_at": _now(),
        }
        path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        return path
