#!/usr/bin/env python3
"""Opt-in LIVE ingestion: Barrett et al. (2025, arXiv:2506.13459) Parkes UWL eclipse catalog.

Prepares the Parkes Murriyang Ultra-Wideband Low (UWL; 0.704-4.032 GHz) exoplanet-eclipse
narrowband technosignature search of Barrett et al. (2025, arXiv:2506.13459, CC BY 4.0) for
the shared v0.5.0 per-beam sensitivity ledger (``SensitivityLedgerFile``, ruling v0.5.0-R1).

Exactly one mode must be chosen:

``--dry-run``
    100% offline rehearsal. Builds a seeded in-memory SYNTHETIC fixture (``synthetic_proxy``)
    reproducing the exact structural edge cases of Barrett et al. (2025) Table 1 — including
    single-pol vs. dual-pol epochs (``sqrt(2)`` sensitivity ratio, e.g. TIC 370133522 at
    ``1.34e12 W / 9.46e11 W = 1.4165`` vs. ``sqrt(2) = 1.4142``), shared-session multi-planet
    host labels (e.g. TOI 836.01 and TOI 836.02 collapsing to 1 physical host star), and
    extragalactic/negative-distance quarantine checks — validates ``SensitivityLedgerFile``
    and runs all mechanical physics integrity checks. Zero outbound network calls, zero files
    written to ``data/``.
``--fetch``
    Live fetch (opt-in, executed in v0.5.0b from a clean committed ``code_git_sha``).
    Downloads the arXiv:2506.13459 LaTeX source / Table 1, parses all 27 target rows across
    25 observing sessions, resolves canonical Gaia DR3/DR4 decimal-string source IDs against
    ARI / ESA Gaia TAP, caches raw replies with a SHA-256 manifest under gitignored
    ``data/cache/parkes_uwl_barrett_2025/``, and writes a run receipt under
    ``runs/parkes_uwl_barrett_2025/``. Refuses a dirty git tree unless ``--allow-dirty``
    (in which case the receipt can never be promoted).
``--promote-from <receipt.json>``
    100% offline. Refuses a dirty or unknown ``code_git_sha``, synthetic data tiers, failed
    physics integrity checks (``n_pol`` ``sqrt(2)`` ratio, shared-session host collapse,
    positive distances and extragalactic quarantine), or oversized (>= 5 MB) output. Writes
    the compact catalog CSV, SHA-256-sealed ``SensitivityLedgerFile`` JSON, and opt-in
    ``Survey`` YAML (omitting ``fixed_power_recovery_path`` so Parkes UWL enters
    ``fixed_power_eirp`` strictly as ``illustrative_calibration`` per v0.5.0-R4 / v0.2.3-R7).

Usage:
    uv run python scripts/fetch_parkes_uwl_barrett_2025.py --dry-run
    uv run python scripts/fetch_parkes_uwl_barrett_2025.py --fetch
    uv run python scripts/fetch_parkes_uwl_barrett_2025.py --promote-from runs/parkes_uwl_barrett_2025/<r>.json
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sys
import tarfile
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import astropy.units as u
import numpy as np
import yaml
from astropy.coordinates import SkyCoord
from astropy.time import Time

from fermi_desk.errors import FermiDeskError, SchemaValidationError
from fermi_desk.inference.engine import canonical_sha256, git_state
from fermi_desk.models import radio
from fermi_desk.registry import (
    beam_ledger_from_file,
    seal_sensitivity_ledger,
    sensitivity_ledger_bytes,
)
from fermi_desk.schemas import (
    DEFAULT_DOMAIN_QUARANTINE_MAX_PC,
    SENSITIVITY_LEDGER_MAX_BYTES,
    SensitivityLedgerFile,
    Survey,
    is_extragalactic_source_class,
)

ROOT = Path(__file__).resolve().parents[1]
KIND = "parkes_uwl_barrett_2025"
SURVEY_ID = "parkes_uwl_barrett_2025"
POINTING_GROUP_ID = "parkes_uwl_barrett_2025_eclipse"
ARXIV_ID = "2506.13459"
ARXIV_SOURCE_URL = f"https://arxiv.org/src/{ARXIV_ID}"
UA = "fermi-desk-parkes-uwl-fetch/0.5.0 (MIT)"
SOURCE_CITATION = (
    "Barrett et al. 2025, arXiv:2506.13459 (CC BY 4.0) — Parkes Murriyang UWL "
    "exoplanet-eclipse narrowband technosignature search (27 exoplanets / 25 sessions; "
    "22 analyzed host stars across 24 sessions excluding corrupt TIC 251852984)"
)

CACHE_DIR = ROOT / "data/cache/parkes_uwl_barrett_2025"
OUT_DIR = ROOT / "runs/parkes_uwl_barrett_2025"
DEFAULT_CATALOG_OUT = ROOT / "data/catalogs/parkes_uwl_barrett_2025_targets.csv"
DEFAULT_LEDGER_OUT = ROOT / "data/catalogs/parkes_uwl_barrett_2025_ledger.json"
DEFAULT_SURVEY_OUT = ROOT / "data/surveys/parkes_uwl_barrett_2025.yaml"

# Published Parkes Murriyang UWL receiver & turboSETI parameters
# (Hobbs et al. 2020; Barrett et al. 2025, arXiv:2506.13459 §3-§4.1.1).
PARKES_UWL_FREQ_MIN_MHZ = 704.0
PARKES_UWL_FREQ_MAX_MHZ = 4032.0
PARKES_UWL_BEAM_FWHM_ARCMIN = 14.4  # 64 m dish at ~1.4 GHz reference band
PARKES_UWL_CHANNEL_BW_HZ = 2.0  # Barrett et al. (2025) §4.1.1 B = 2 Hz
PARKES_UWL_SNR_THRESHOLD = 10.0  # Barrett et al. (2025) §3 / §4.1.1 S/N_min = 10
PARKES_UWL_DRIFT_RANGE_HZ_S = (-4.0, 4.0)  # Barrett et al. (2025) §3 max drift +/-4 Hz/s
PARKES_UWL_DEFAULT_SEFD_JY = 33.0  # Barrett et al. (2025) §4.1.1 minimum median SEFD at 1664 MHz
PARKES_UWL_DEFAULT_INT_S = 300.0  # Barrett et al. (2025) §4.1.1 5-minute cadence
NPOL_RATIO_REL_TOL = 0.01  # 1% rounding tolerance around sqrt(2) (e.g. 1.34e12 / 9.46e11 = 1.4165)
EIRP_PRINT_REL_TOL = 0.01  # 1% rounding tolerance for 3-sig-fig printed EIRP_min values
MAX_CONSECUTIVE_FAILURES = 3
SYNTHETIC_ID_BASE = 9_500_000_000_000_000_000

TAP_ENDPOINTS = {
    "esa": {
        "url": "https://gea.esac.esa.int/tap-server/tap/sync",
        "label": "ESA Gaia Archive TAP (gea.esac.esa.int)",
        "gaia_source": "gaiadr3.gaia_source",
    },
    "ari": {
        "url": "https://gaia.ari.uni-heidelberg.de/tap/sync",
        "label": "ARI Heidelberg Gaia TAP (gaia.ari.uni-heidelberg.de)",
        "gaia_source": "gaiadr3.gaia_source",
    },
}

_CLEAN_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_GAIA_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")


@dataclass(frozen=True)
class RawParkesRow:
    """One parsed row from Barrett et al. (2025) Table 1 (or synthetic dry-run fixture)."""

    target_name: str
    session_id: str
    beam_id: str
    ra_deg: float
    dec_deg: float
    distance_pc: float
    dist_source: str
    n_pol: int
    integration_time_s: float
    sefd_jy: float
    channel_bandwidth_hz: float
    snr_threshold: float
    epoch_utc: str
    printed_eirp_min_w: float | None = None
    gaia_dr3_source_id: str | None = None
    gaia_dr4_source_id: str | None = None
    source_class: str = "star"
    domain_status: str = "galactic_stellar"


@dataclass(frozen=True)
class PhysicsIntegrityReport:
    """Mechanical physics checks verified offline in --dry-run and --promote-from."""

    passed: bool
    n_rows_input: int
    n_galactic_observations: int
    n_unique_physical_stars: int
    n_multi_epoch_collapses: int
    n_shared_session_collapses: int
    n_quarantined_extragalactic: int
    n_pol_ratio_checks: list[dict[str, Any]]
    failures: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "n_rows_input": self.n_rows_input,
            "n_galactic_observations": self.n_galactic_observations,
            "n_unique_physical_stars": self.n_unique_physical_stars,
            "n_multi_epoch_collapses": self.n_multi_epoch_collapses,
            "n_shared_session_collapses": self.n_shared_session_collapses,
            "n_quarantined_extragalactic": self.n_quarantined_extragalactic,
            "n_pol_ratio_checks": list(self.n_pol_ratio_checks),
            "failures": list(self.failures),
        }


# ------------------------------------------------------------ physics verification
def verify_physics_integrity(
    ledger_doc: Mapping[str, Any],
    *,
    pointing_group_id: str = POINTING_GROUP_ID,
    domain_quarantine_max_pc: float = DEFAULT_DOMAIN_QUARANTINE_MAX_PC,
    npol_rel_tol: float = NPOL_RATIO_REL_TOL,
) -> PhysicsIntegrityReport:
    """Re-verify Parkes UWL physics invariants completely offline.

    Checks:
    1. Strict ``SensitivityLedgerFile`` schema, ``content_sha256`` seal, and ``< 5 MB`` size.
    2. Positive distances (``d > 0 pc``) and extragalactic quarantine
       (no ``galactic_stellar`` row beyond ``domain_quarantine_max_pc`` or with an
       extragalactic ``source_class``).
    3. Single-pol vs. dual-pol ``sqrt(2)`` sensitivity scaling on any star observed in both
       ``n_pol=1`` and ``n_pol=2`` epochs (matching e.g. ``1.34e12 / 9.46e11 = 1.4165`` vs.
       ``sqrt(2) = 1.4142`` within ``npol_rel_tol``).
    4. Shared-session multi-planet host collapse via
       ``models.radio.deduplicate_multi_survey_targets``: rows sharing one observing session
       on the same host star collapse to 1 physical host star and 1 effective observation.
    """
    failures: list[str] = []
    raw_bytes = sensitivity_ledger_bytes(ledger_doc)
    if len(raw_bytes) >= SENSITIVITY_LEDGER_MAX_BYTES:
        failures.append(
            f"ledger size {len(raw_bytes)} bytes is not strictly < {SENSITIVITY_LEDGER_MAX_BYTES}"
        )
    try:
        rec = SensitivityLedgerFile.model_validate(ledger_doc)
    except (FermiDeskError, ValueError) as exc:
        return PhysicsIntegrityReport(
            passed=False,
            n_rows_input=len(ledger_doc.get("target_beam_links") or []),
            n_galactic_observations=0,
            n_unique_physical_stars=0,
            n_multi_epoch_collapses=0,
            n_shared_session_collapses=0,
            n_quarantined_extragalactic=0,
            n_pol_ratio_checks=[],
            failures=[f"schema validation failed: {type(exc).__name__}: {exc}"],
        )

    body = {k: v for k, v in ledger_doc.items() if k != "content_sha256"}
    if canonical_sha256(body) != rec.content_sha256:
        failures.append("content_sha256 seal mismatch")

    ceiling = min(float(rec.domain_quarantine_max_pc), float(domain_quarantine_max_pc))
    beam_map = {r.beam_id: r for r in rec.rows}

    # Check 2: positive distances, extragalactic quarantine, and printed EIRP_min reconciliation.
    for link in rec.target_beam_links:
        if not (math.isfinite(link.distance_pc) and link.distance_pc > 0.0):
            failures.append(f"{link.target_name}: non-positive distance_pc={link.distance_pc}")
        if link.domain_status == "galactic_stellar" and (
            link.distance_pc > ceiling or is_extragalactic_source_class(link.source_class)
        ):
            failures.append(
                f"{link.target_name}: extragalactic target (d={link.distance_pc} pc, "
                f"class={link.source_class!r}) not quarantined"
            )
        if link.domain_status == "galactic_stellar" and link.printed_eirp_min_w is not None:
            bm = beam_map[link.beam_id]
            e_calc = float(
                radio.min_detectable_eirp(link.distance_pc * u.pc, bm.min_detectable_flux).to_value(
                    u.W
                )
            )
            if not math.isclose(link.printed_eirp_min_w, e_calc, rel_tol=EIRP_PRINT_REL_TOL):
                failures.append(
                    f"{link.target_name} ({link.beam_id}): printed_eirp_min_w="
                    f"{link.printed_eirp_min_w:.4g} W disagrees with computed "
                    f"{e_calc:.4g} W (rel_tol={EIRP_PRINT_REL_TOL})"
                )

    # Check 3: single-pol vs. dual-pol sqrt(2) sensitivity ratio across multi-epoch stars.
    npol_checks: list[dict[str, Any]] = []
    by_star_links: dict[str, list[tuple[Any, Any]]] = {}
    for link in rec.target_beam_links:
        if link.domain_status == "extragalactic_quarantined":
            continue
        star_key = link.gaia_dr4_source_id or link.gaia_dr3_source_id or link.target_name
        by_star_links.setdefault(star_key, []).append((link, beam_map[link.beam_id]))

    sqrt2 = math.sqrt(2.0)
    for star_key, entries in by_star_links.items():
        pol1 = [(lk, bm) for lk, bm in entries if bm.n_pol == 1]
        pol2 = [(lk, bm) for lk, bm in entries if bm.n_pol == 2]
        if not (pol1 and pol2):
            continue
        lk1, bm1 = pol1[0]
        lk2, bm2 = pol2[0]
        # Only compare flux/EIRP directly when integration time, channel width, SEFD, and SNR match.
        same_setup = (
            math.isclose(bm1.integration_time_s, bm2.integration_time_s, rel_tol=1e-6)
            and math.isclose(bm1.channel_bandwidth_hz, bm2.channel_bandwidth_hz, rel_tol=1e-6)
            and math.isclose(bm1.snr_threshold, bm2.snr_threshold, rel_tol=1e-6)
            and (
                bm1.sefd_jy is not None
                and bm2.sefd_jy is not None
                and math.isclose(bm1.sefd_jy, bm2.sefd_jy, rel_tol=1e-6)
            )
        )
        e1_comp = float(
            radio.min_detectable_eirp(lk1.distance_pc * u.pc, bm1.min_detectable_flux).to_value(u.W)
        )
        e2_comp = float(
            radio.min_detectable_eirp(lk2.distance_pc * u.pc, bm2.min_detectable_flux).to_value(u.W)
        )
        comp_ratio = e1_comp / e2_comp
        printed_ratio = (
            lk1.printed_eirp_min_w / lk2.printed_eirp_min_w
            if (lk1.printed_eirp_min_w is not None and lk2.printed_eirp_min_w is not None)
            else None
        )
        ok_comp = (not same_setup) or math.isclose(comp_ratio, sqrt2, rel_tol=npol_rel_tol)
        ok_printed = (
            printed_ratio is None
            or not same_setup
            or math.isclose(printed_ratio, sqrt2, rel_tol=npol_rel_tol)
        )
        npol_checks.append(
            {
                "star_key": star_key,
                "target_name": lk1.target_name,
                "beam_npol1": bm1.beam_id,
                "beam_npol2": bm2.beam_id,
                "computed_ratio_npol1_over_npol2": comp_ratio,
                "printed_ratio_npol1_over_npol2": printed_ratio,
                "expected_sqrt2": sqrt2,
                "same_setup": same_setup,
                "passed": bool(ok_comp and ok_printed),
            }
        )
        if not ok_comp:
            failures.append(
                f"{lk1.target_name}: computed n_pol=1/n_pol=2 EIRP ratio {comp_ratio:.6f} "
                f"disagrees with sqrt(2)={sqrt2:.6f} (rel_tol={npol_rel_tol})"
            )
        if not ok_printed:
            failures.append(
                f"{lk1.target_name}: printed n_pol=1/n_pol=2 EIRP ratio {printed_ratio:.6f} "
                f"disagrees with sqrt(2)={sqrt2:.6f} (rel_tol={npol_rel_tol})"
            )

    # Check 4: deduplication (shared-session multi-planet host collapse + multi-epoch collapse).
    try:
        beam_ledger = beam_ledger_from_file(
            rec,
            pointing_group_id=pointing_group_id,
            domain_quarantine_max_pc=ceiling,
        )
        union = radio.deduplicate_multi_survey_targets(
            [beam_ledger], domain_quarantine_max_pc=ceiling
        )
    except (FermiDeskError, ValueError) as exc:
        failures.append(f"deduplication failed: {type(exc).__name__}: {exc}")
        return PhysicsIntegrityReport(
            passed=False,
            n_rows_input=len(rec.target_beam_links),
            n_galactic_observations=0,
            n_unique_physical_stars=0,
            n_multi_epoch_collapses=0,
            n_shared_session_collapses=0,
            n_quarantined_extragalactic=0,
            n_pol_ratio_checks=npol_checks,
            failures=failures,
        )

    prov = union.provenance
    return PhysicsIntegrityReport(
        passed=len(failures) == 0,
        n_rows_input=len(rec.target_beam_links),
        n_galactic_observations=len(beam_ledger.observations),
        n_unique_physical_stars=prov.n_unique_physical_stars,
        n_multi_epoch_collapses=prov.n_multi_epoch_collapses,
        n_shared_session_collapses=prov.n_shared_session_collapses,
        n_quarantined_extragalactic=prov.n_quarantined_extragalactic,
        n_pol_ratio_checks=npol_checks,
        failures=failures,
    )


# ------------------------------------------------------------ assembly helpers
def build_ledger_and_catalog(
    rows: Sequence[RawParkesRow],
    *,
    data_tier: str,
    code_git_sha: str | None = None,
    survey_id: str = SURVEY_ID,
    pointing_group_id: str = POINTING_GROUP_ID,
    source_citation: str = SOURCE_CITATION,
    domain_quarantine_max_pc: float = DEFAULT_DOMAIN_QUARANTINE_MAX_PC,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Assemble a sealed ``SensitivityLedgerFile`` dict and deduplicated catalog rows."""
    beam_rows: dict[str, dict[str, Any]] = {}
    links: list[dict[str, Any]] = []
    for row in rows:
        if row.beam_id not in beam_rows:
            s_min_jy = float(
                (
                    row.snr_threshold
                    * (row.sefd_jy * u.Jy)
                    * math.sqrt(row.channel_bandwidth_hz / (row.n_pol * row.integration_time_s))
                ).to_value(u.Jy)
            )
            beam_rows[row.beam_id] = {
                "beam_id": row.beam_id,
                "pointing_id": f"{pointing_group_id}:{row.session_id}",
                "session_id": row.session_id,
                "ra_deg": float(row.ra_deg % 360.0),
                "dec_deg": float(row.dec_deg),
                "beam_model": "gaussian_fwhm",
                "beam_fwhm_arcmin": PARKES_UWL_BEAM_FWHM_ARCMIN,
                "freq_min_mhz": PARKES_UWL_FREQ_MIN_MHZ,
                "freq_max_mhz": PARKES_UWL_FREQ_MAX_MHZ,
                "channel_bandwidth_hz": float(row.channel_bandwidth_hz),
                "integration_time_s": float(row.integration_time_s),
                "snr_threshold": float(row.snr_threshold),
                "n_pol": int(row.n_pol),
                "sefd_jy": float(row.sefd_jy),
                "minimum_flux_limit_jy": s_min_jy,
                "epoch_utc": row.epoch_utc,
                "recovery_artifact_id": None,
                "domain_quarantine": (
                    "extragalactic_quarantined"
                    if row.domain_status == "extragalactic_quarantined"
                    else "galactic_stellar"
                ),
                "drift_rate_range_hz_s": list(PARKES_UWL_DRIFT_RANGE_HZ_S),
            }
        link_entry: dict[str, Any] = {
            "target_name": row.target_name,
            "beam_id": row.beam_id,
            "gaia_dr3_source_id": row.gaia_dr3_source_id,
            "gaia_dr4_source_id": row.gaia_dr4_source_id,
            "ra_deg": float(row.ra_deg % 360.0),
            "dec_deg": float(row.dec_deg),
            "distance_pc": float(row.distance_pc),
            "dist_source": row.dist_source,
            "theta_arcmin": 0.0,
            "domain_status": row.domain_status,
            "source_class": row.source_class,
            "session_id": row.session_id,
            "printed_eirp_min_w": row.printed_eirp_min_w,
        }
        links.append(link_entry)

    doc_unsealed: dict[str, Any] = {
        "schema_version": 1,
        "survey_id": survey_id,
        "data_tier": data_tier,
        "source_citation": source_citation,
        "domain_quarantine_max_pc": float(domain_quarantine_max_pc),
        "rows": list(beam_rows.values()),
        "target_beam_links": links,
        "code_git_sha": code_git_sha,
        "created_at_utc": datetime.now(UTC).isoformat(),
    }
    ledger_doc = seal_sensitivity_ledger(doc_unsealed)
    rec = SensitivityLedgerFile.model_validate(ledger_doc)
    beam_ledger = beam_ledger_from_file(
        rec, pointing_group_id=pointing_group_id, domain_quarantine_max_pc=domain_quarantine_max_pc
    )
    union = radio.deduplicate_multi_survey_targets(
        [beam_ledger], domain_quarantine_max_pc=domain_quarantine_max_pc
    )
    catalog_rows = [
        {
            "target_name": star.target_name.split(" / ", 1)[0].strip(),
            "ra_deg": f"{star.ra_deg:.6f}",
            "dec_deg": f"{star.dec_deg:.6f}",
            "dist_pc": f"{star.distance.to_value(u.pc):.6f}",
            "dist_source": star.dist_source,
            "gaia_dr3_source_id": star.gaia_dr3_source_id or "",
            "pointing_group_id": pointing_group_id,
            "data_tier": data_tier,
            "domain_status": "galactic_stellar",
        }
        for star in union.stars
    ]
    return ledger_doc, catalog_rows


def catalog_csv_bytes(catalog_rows: Sequence[Mapping[str, Any]]) -> bytes:
    """Serialize catalog rows to deterministic UTF-8 CSV bytes."""
    buf = io.StringIO()
    cols = [
        "target_name",
        "ra_deg",
        "dec_deg",
        "dist_pc",
        "dist_source",
        "gaia_dr3_source_id",
        "pointing_group_id",
        "data_tier",
        "domain_status",
    ]
    writer = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    writer.writeheader()
    for r in catalog_rows:
        writer.writerow({k: r.get(k, "") for k in cols})
    return buf.getvalue().encode("utf-8")


# ------------------------------------------------------ synthetic offline fixture
def build_synthetic_dry_run_rows(seed: int = 42) -> list[RawParkesRow]:
    """Deterministic SYNTHETIC fixture exercising all Barrett et al. (2025) structural cases.

    * 27 target rows across 25 sessions (``synthetic_proxy``, never real archive data):
      - Multi-epoch single-pol vs. dual-pol pair (``SYNTHETIC_TIC_370133522``):
        SEFD & integration matched so ``n_pol=1 / n_pol=2`` gives exact ``sqrt(2)``,
        with printed EIRP ``1.34e12 W`` vs. ``9.46e11 W`` (ratio ``1.4165`` vs. ``1.4142``).
      - Shared-session multi-planet host pair (``SYNTHETIC_TOI_836.01`` and
        ``SYNTHETIC_TOI_836.02``) sharing one ``session_id`` / ``beam_id`` and Gaia ID,
        collapsing to 1 physical host star.
      - 23 additional synthetic Galactic exoplanet host targets across distinct sessions.
    """
    rng = np.random.default_rng(np.random.SeedSequence([int(seed), 0x504B5557]))
    rows: list[RawParkesRow] = []

    # Case A: Multi-epoch single-pol vs. dual-pol pair (Barrett et al. 2025 TIC 370133522 pattern).
    # Choose distance so dual-pol F_min produces ~9.46e11 W and single-pol produces ~1.34e12 W.
    f_min_pol2 = float(
        radio.min_detectable_flux(
            radio.Radiometer(
                PARKES_UWL_DEFAULT_SEFD_JY * u.Jy,
                PARKES_UWL_SNR_THRESHOLD,
                PARKES_UWL_CHANNEL_BW_HZ * u.Hz,
                PARKES_UWL_DEFAULT_INT_S * u.s,
                2,
            )
        ).to_value(u.W / u.m**2)
    )
    d_tic_pc = float((math.sqrt(9.46e11 / (4.0 * math.pi * f_min_pol2)) * u.m).to_value(u.pc))
    g3_tic = str(SYNTHETIC_ID_BASE + 101)
    rows.append(
        RawParkesRow(
            target_name="SYNTHETIC_TIC_370133522",
            session_id="S01_pol1",
            beam_id="B01_TIC_370133522_pol1",
            ra_deg=112.45,
            dec_deg=-41.20,
            distance_pc=d_tic_pc,
            dist_source="synthetic_proxy",
            n_pol=1,
            integration_time_s=PARKES_UWL_DEFAULT_INT_S,
            sefd_jy=PARKES_UWL_DEFAULT_SEFD_JY,
            channel_bandwidth_hz=PARKES_UWL_CHANNEL_BW_HZ,
            snr_threshold=PARKES_UWL_SNR_THRESHOLD,
            epoch_utc="2024-06-10T04:15:00+00:00",
            printed_eirp_min_w=1.34e12,
            gaia_dr3_source_id=g3_tic,
        )
    )
    rows.append(
        RawParkesRow(
            target_name="SYNTHETIC_TIC_370133522",
            session_id="S02_pol2",
            beam_id="B02_TIC_370133522_pol2",
            ra_deg=112.45,
            dec_deg=-41.20,
            distance_pc=d_tic_pc,
            dist_source="synthetic_proxy",
            n_pol=2,
            integration_time_s=PARKES_UWL_DEFAULT_INT_S,
            sefd_jy=PARKES_UWL_DEFAULT_SEFD_JY,
            channel_bandwidth_hz=PARKES_UWL_CHANNEL_BW_HZ,
            snr_threshold=PARKES_UWL_SNR_THRESHOLD,
            epoch_utc="2024-06-18T05:30:00+00:00",
            printed_eirp_min_w=9.46e11,
            gaia_dr3_source_id=g3_tic,
        )
    )

    # Case B: Shared-session multi-planet host pair (TOI 836.01 / TOI 836.02 pattern).
    g3_toi836 = str(SYNTHETIC_ID_BASE + 201)
    for label in ("SYNTHETIC_TOI_836.01", "SYNTHETIC_TOI_836.02"):
        rows.append(
            RawParkesRow(
                target_name=label,
                session_id="S03_TOI836",
                beam_id="B03_TOI_836",
                ra_deg=225.08,
                dec_deg=-24.45,
                distance_pc=27.5,
                dist_source="synthetic_proxy",
                n_pol=2,
                integration_time_s=PARKES_UWL_DEFAULT_INT_S,
                sefd_jy=PARKES_UWL_DEFAULT_SEFD_JY,
                channel_bandwidth_hz=PARKES_UWL_CHANNEL_BW_HZ,
                snr_threshold=PARKES_UWL_SNR_THRESHOLD,
                epoch_utc="2024-07-02T11:00:00+00:00",
                gaia_dr3_source_id=g3_toi836,
            )
        )

    # Case C: Remaining 23 synthetic exoplanet host sessions (total: 27 rows, 25 sessions,
    # 25 unique physical stars after 1 multi-epoch collapse and 1 shared-session collapse).
    for idx in range(1, 24):
        sid = f"S{idx + 3:02d}"
        bid = f"B{idx + 3:02d}_HOST_{idx:02d}"
        ra = float(rng.uniform(0.0, 359.5))
        dec = float(rng.uniform(-75.0, 15.0))
        dist = float(rng.uniform(12.0, 180.0))
        rows.append(
            RawParkesRow(
                target_name=f"SYNTHETIC_PARKES_HOST_{idx:02d}",
                session_id=sid,
                beam_id=bid,
                ra_deg=ra,
                dec_deg=dec,
                distance_pc=dist,
                dist_source="synthetic_proxy",
                n_pol=2,
                integration_time_s=PARKES_UWL_DEFAULT_INT_S,
                sefd_jy=PARKES_UWL_DEFAULT_SEFD_JY,
                channel_bandwidth_hz=PARKES_UWL_CHANNEL_BW_HZ,
                snr_threshold=PARKES_UWL_SNR_THRESHOLD,
                epoch_utc=f"2024-08-{(idx % 28) + 1:02d}T12:00:00+00:00",
                gaia_dr3_source_id=str(SYNTHETIC_ID_BASE + 300 + idx),
            )
        )
    return rows


# ----------------------------------------------------------- live parser helpers
_TNOTE_RE = re.compile(r"\\tnote\{[^}]+\}")
_EIRP_TEX_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*\\times\s*10\^\{([+-]?[0-9]+)\}")


def parse_coordinate_deg(ra_str: str, dec_str: str) -> tuple[float, float]:
    """Parse sexagesimal (including ``00h41m22.68s`` / ``-37d20m34.80s``) or decimal RA/Dec."""
    ra_s = ra_str.strip()
    dec_s = dec_str.strip()
    try:
        ra_val = float(ra_s)
        dec_val = float(dec_s)
        if not (0.0 <= ra_val < 360.0 and -90.0 <= dec_val <= 90.0):
            raise SchemaValidationError(f"Coordinates out of range: ({ra_val}, {dec_val})")
        return ra_val, dec_val
    except ValueError:
        coord = SkyCoord(ra_s, dec_s, unit=(u.hourangle, u.deg), frame="icrs")
        return float(coord.ra.deg % 360.0), float(coord.dec.deg)


def _jd_to_iso_utc(jd: float) -> str:
    return str(Time(jd, format="jd", scale="utc").utc.isot) + "Z"


def parse_barrett_2025_latex_table(tex_source: str) -> dict[str, Any]:
    """Parse Barrett et al. (2025, arXiv:2506.13459) Table 1 (``tab:TSI``) LaTeX source.

    Handles:
    - Multi-planet shared-session continuation rows (``HD 108236 b-e`` on ``TIC 260647166``;
      ``TOI 836.01/.02`` on ``TIC 440887364``).
    - Multi-epoch continuation rows (``TIC 370133522`` single-pol & dual-pol epochs;
      ``TIC 80166433`` two single-pol epochs).
    - Single-polarization ``*`` markers (``n_pol=1`` vs. default ``n_pol=2``).
    - Corrupt/unanalyzed observations with blank ``EIRP_min`` (``TIC 251852984`` /
      ``TIC 323.01``, Table 1 footnote ``b``), which are recorded in
      ``excluded_corrupt_targets`` and never assigned a fabricated null limit.
    """
    m = re.search(
        r"\\label\{tab:TSI\}.*?\\begin\{tabular\}\{[^}]+\}(.*?)\\end\{tabular\}",
        tex_source,
        re.S,
    )
    body = m.group(1) if m is not None else tex_source

    cur_host: str | None = None
    cur_dist_pc: float | None = None
    cur_ra_deg: float | None = None
    cur_dec_deg: float | None = None
    cur_planet: str | None = None
    cur_obs_jd: float | None = None
    cur_n_pol: int | None = None
    cur_eirp_w: float | None = None
    cur_session_id: str | None = None
    cur_beam_id: str | None = None
    epoch_counter_by_host: dict[str, int] = {}

    analyzed_rows: list[dict[str, Any]] = []
    excluded_corrupt: list[dict[str, Any]] = []
    all_hosts: set[str] = set()
    all_sessions: set[tuple[str, float]] = set()
    all_planets: set[tuple[str, str]] = set()

    for raw_line in body.splitlines():
        line = raw_line.split("%", 1)[0].strip()
        if "&" not in line or "\\\\" not in line or "\\headrow" in line:
            continue
        cols = [c.strip() for c in line.split("\\\\", 1)[0].split("&")]
        if len(cols) < 13:
            continue

        tic = _TNOTE_RE.sub("", cols[0]).strip()
        dist_s = cols[2].strip()
        ra_s = cols[3].strip()
        dec_s = cols[4].strip()
        planet_s = cols[5].strip()
        obs_jd_s = cols[10].strip()
        eirp_s = cols[12].strip()

        if tic:
            if not re.match(r"^(?:TIC|TOI|GJ|HD|HIP|LHS|WD|LTT|K2-|WASP-|HAT-)", tic):
                continue
            cur_host = tic
            cur_dist_pc = float(dist_s)
            cur_ra_deg, cur_dec_deg = parse_coordinate_deg(ra_s, dec_s)
            cur_planet = planet_s or tic
            all_hosts.add(cur_host)
        elif cur_host is None:
            continue

        planet_label = planet_s if planet_s else (cur_planet or cur_host)
        all_planets.add((cur_host, planet_label))

        if obs_jd_s:
            cur_obs_jd = float(obs_jd_s)
            all_sessions.add((cur_host, cur_obs_jd))
            epoch_idx = epoch_counter_by_host.get(cur_host, 0) + 1
            epoch_counter_by_host[cur_host] = epoch_idx
            jd_tag = f"{cur_obs_jd:.3f}".replace(".", "_")
            host_slug = cur_host.replace(" ", "_")
            cur_session_id = f"S_{host_slug}_JD{jd_tag}"
            if eirp_s:
                cur_n_pol = 1 if "*" in eirp_s else 2
                em = _EIRP_TEX_RE.search(eirp_s)
                if em is None:
                    raise SchemaValidationError(
                        f"Could not parse EIRP value {eirp_s!r} for {cur_host}"
                    )
                cur_eirp_w = float(em.group(1)) * (10.0 ** int(em.group(2)))
                cur_beam_id = f"B_{host_slug}_E{epoch_idx}_pol{cur_n_pol}"
            else:
                cur_n_pol = None
                cur_eirp_w = None
                cur_beam_id = None

        assert cur_host is not None and cur_dist_pc is not None
        assert cur_ra_deg is not None and cur_dec_deg is not None
        assert cur_obs_jd is not None and cur_session_id is not None

        if cur_eirp_w is None or cur_n_pol is None or cur_beam_id is None:
            excluded_corrupt.append(
                {
                    "host_target_name": cur_host,
                    "planet_label": planet_label,
                    "ra_deg": cur_ra_deg,
                    "dec_deg": cur_dec_deg,
                    "distance_pc": cur_dist_pc,
                    "obs_epoch_jd": cur_obs_jd,
                    "epoch_utc": _jd_to_iso_utc(cur_obs_jd),
                    "reason": (
                        "Corrupt data files upon analysis; no EIRP_min metric reported "
                        "(Barrett et al. 2025 Table 1 footnote b; excluded from N_stars=22)"
                    ),
                }
            )
            continue

        analyzed_rows.append(
            {
                "host_target_name": cur_host,
                "planet_label": planet_label,
                "target_name": f"{cur_host} / {planet_label}",
                "session_id": cur_session_id,
                "beam_id": cur_beam_id,
                "ra_deg": cur_ra_deg,
                "dec_deg": cur_dec_deg,
                "distance_pc": cur_dist_pc,
                "n_pol": cur_n_pol,
                "obs_epoch_jd": cur_obs_jd,
                "epoch_utc": _jd_to_iso_utc(cur_obs_jd),
                "printed_eirp_min_w": cur_eirp_w,
            }
        )

    if not analyzed_rows:
        raise SchemaValidationError(
            f"No Barrett et al. (2025, arXiv:{ARXIV_ID}) Table 1 rows parsed from LaTeX source"
        )
    return {
        "analyzed_rows": analyzed_rows,
        "excluded_corrupt_targets": excluded_corrupt,
        "table1_counts": {
            "n_table1_exoplanets": len(all_planets),
            "n_table1_sessions": len(all_sessions),
            "n_table1_host_stars": len(all_hosts),
            "n_excluded_corrupt_targets": len(excluded_corrupt),
            "n_analyzed_planet_epoch_rows": len(analyzed_rows),
            "n_analyzed_sessions": len({r["session_id"] for r in analyzed_rows}),
            "n_analyzed_host_stars": len({r["host_target_name"] for r in analyzed_rows}),
        },
    }


def _http_get_bytes(url: str, *, timeout_s: float = 60.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return resp.read()


def _query_gaia_batch_cones(
    endpoint_key: str,
    hosts: Sequence[tuple[str, float, float, float]],
    *,
    radius_arcsec: float = 15.0,
) -> tuple[dict[str, dict[str, Any]], str, bytes]:
    """Query ESA/ARI Gaia DR3 TAP in one batch ADQL query and match each host star."""
    ep = TAP_ENDPOINTS[endpoint_key]
    r_deg = radius_arcsec / 3600.0
    conds = " OR ".join(
        f"1=CONTAINS(POINT('ICRS', ra, dec), CIRCLE('ICRS', {ra:.6f}, {dec:.6f}, {r_deg:.6f}))"
        for _, _, ra, dec in hosts
    )
    adql = (
        f"SELECT source_id, ra, dec, parallax, parallax_error, ruwe, phot_g_mean_mag "
        f"FROM {ep['gaia_source']} WHERE {conds}"
    )
    params = urllib.parse.urlencode(
        {"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": adql}
    ).encode("utf-8")
    req = urllib.request.Request(ep["url"], data=params, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=90.0) as resp:
        raw_bytes = resp.read()
    text = raw_bytes.decode("utf-8")
    gaia_rows = list(csv.DictReader(io.StringIO(text)))

    resolved: dict[str, dict[str, Any]] = {}
    fetched_utc = datetime.now(UTC).isoformat()
    adql_sha = hashlib.sha256(adql.encode("utf-8")).hexdigest()
    for host, d_pc, ra_deg, dec_deg in hosts:
        sc = SkyCoord(ra_deg * u.deg, dec_deg * u.deg)
        cands: list[tuple[bool, float, float, dict[str, Any]]] = []
        for gr in gaia_rows:
            sid = (gr.get("source_id") or "").strip()
            if not _GAIA_ID_RE.match(sid):
                continue
            gc = SkyCoord(float(gr["ra"]) * u.deg, float(gr["dec"]) * u.deg)
            sep_arcsec = float(sc.separation(gc).arcsec)
            if sep_arcsec > radius_arcsec:
                continue
            plx = float(gr["parallax"]) if gr.get("parallax") else None
            d_gaia = (1000.0 / plx) if (plx is not None and plx > 0.0) else None
            gmag = float(gr["phot_g_mean_mag"]) if gr.get("phot_g_mean_mag") else 99.0
            ruwe = float(gr["ruwe"]) if gr.get("ruwe") else None
            dist_consistent = d_gaia is not None and abs(d_gaia - d_pc) / d_pc <= 0.15
            cands.append(
                (
                    not dist_consistent,
                    sep_arcsec > 2.0,
                    gmag,
                    {
                        "gaia_dr3_source_id": sid,
                        "ra_deg_gaia": float(gr["ra"]),
                        "dec_deg_gaia": float(gr["dec"]),
                        "sep_arcsec": sep_arcsec,
                        "parallax_mas": plx,
                        "distance_gaia_pc": d_gaia,
                        "ruwe": ruwe,
                        "phot_g_mean_mag": gmag if gmag < 99.0 else None,
                        "adql_sha256": adql_sha,
                        "fetched_at_utc": fetched_utc,
                    },
                )
            )
        cands.sort(key=lambda item: (item[0], item[1], item[2], item[3]["sep_arcsec"]))
        if not cands:
            raise SchemaValidationError(
                f"No Gaia DR3 source matched within {radius_arcsec} arcsec of {host} "
                f"({ra_deg:.5f}, {dec_deg:.5f})"
            )
        resolved[host] = cands[0][3]
    return resolved, adql, raw_bytes


def _compute_bl692_overlap(
    catalog_rows: Sequence[Mapping[str, Any]], *, root: Path = ROOT
) -> dict[str, Any]:
    """Audit exact cross-survey star overlap against locked ``bl_692_targets.csv``."""
    bl_path = root / "data/catalogs/bl_692_targets.csv"
    bl_rows = list(csv.DictReader(bl_path.open(encoding="utf-8")))
    bl_by_gid = {
        r["gaia_dr3_source_id"].strip(): r["target_name"]
        for r in bl_rows
        if (r.get("gaia_dr3_source_id") or "").strip()
    }
    bl_coords = SkyCoord(
        [float(r["ra_deg"]) for r in bl_rows] * u.deg,
        [float(r["dec_deg"]) for r in bl_rows] * u.deg,
    )
    gaia_overlaps: list[dict[str, str]] = []
    angular_overlaps_5arcsec: list[dict[str, Any]] = []
    min_sep_arcsec = float("inf")
    nearest_pair: dict[str, Any] | None = None
    for row in catalog_rows:
        gid = str(row.get("gaia_dr3_source_id") or "").strip()
        if gid and gid in bl_by_gid:
            gaia_overlaps.append(
                {
                    "parkes_target_name": str(row["target_name"]),
                    "bl692_target_name": bl_by_gid[gid],
                    "gaia_dr3_source_id": gid,
                }
            )
        sc = SkyCoord(float(row["ra_deg"]) * u.deg, float(row["dec_deg"]) * u.deg)
        seps = sc.separation(bl_coords).arcsec
        idx = int(np.argmin(seps))
        sep = float(seps[idx])
        if sep < min_sep_arcsec:
            min_sep_arcsec = sep
            nearest_pair = {
                "parkes_target_name": str(row["target_name"]),
                "bl692_target_name": bl_rows[idx]["target_name"],
                "separation_arcsec": sep,
            }
        if sep <= 5.0:
            angular_overlaps_5arcsec.append(
                {
                    "parkes_target_name": str(row["target_name"]),
                    "bl692_target_name": bl_rows[idx]["target_name"],
                    "separation_arcsec": sep,
                }
            )
    return {
        "bl692_catalog_sha256": hashlib.sha256(bl_path.read_bytes()).hexdigest(),
        "n_gaia_dr3_id_overlaps": len(gaia_overlaps),
        "n_angular_overlaps_within_5arcsec": len(angular_overlaps_5arcsec),
        "gaia_dr3_id_overlaps": gaia_overlaps,
        "angular_overlaps_within_5arcsec": angular_overlaps_5arcsec,
        "nearest_bl692_star": nearest_pair,
    }


# ------------------------------------------------------------------ CLI modes
def dry_run(args: argparse.Namespace) -> int:
    """100% offline rehearsal on synthetic fixture; verifies physics invariants, writes nothing."""
    rows = build_synthetic_dry_run_rows(seed=args.seed)
    ledger_doc, catalog_rows = build_ledger_and_catalog(
        rows,
        data_tier="synthetic_proxy",
        code_git_sha=None,
        source_citation=f"SYNTHETIC REHEARSAL ({SOURCE_CITATION})",
    )
    report = verify_physics_integrity(ledger_doc)
    csv_bytes = catalog_csv_bytes(catalog_rows)
    ledger_bytes = sensitivity_ledger_bytes(ledger_doc)

    # Also verify fail-closed extragalactic quarantine & negative-distance rejection offline.
    bad_extragalactic_rejected = False
    try:
        bad_doc = json.loads(json.dumps(ledger_doc))
        bad_doc["target_beam_links"].append(
            {
                **bad_doc["target_beam_links"][0],
                "target_name": "SYNTHETIC_QSO_TEST",
                "distance_pc": 90090.09,
                "source_class": "extragalactic_quasar",
                "domain_status": "galactic_stellar",
            }
        )
        bad_doc = seal_sensitivity_ledger(bad_doc)
        SensitivityLedgerFile.model_validate(bad_doc)
    except FermiDeskError:
        bad_extragalactic_rejected = True

    bad_negative_dist_rejected = False
    try:
        bad_neg = json.loads(json.dumps(ledger_doc))
        bad_neg["target_beam_links"].append(
            {
                **bad_neg["target_beam_links"][0],
                "target_name": "SYNTHETIC_NEG_DIST",
                "distance_pc": -15.0,
            }
        )
        bad_neg = seal_sensitivity_ledger(bad_neg)
        SensitivityLedgerFile.model_validate(bad_neg)
    except FermiDeskError:
        bad_negative_dist_rejected = True

    summary = {
        "mode": "dry_run",
        "data_tier": "synthetic_proxy",
        "seed": args.seed,
        "ledger_bytes": len(ledger_bytes),
        "catalog_bytes": len(csv_bytes),
        "n_catalog_stars": len(catalog_rows),
        "physics_integrity": report.as_dict(),
        "extragalactic_fail_closed": bad_extragalactic_rejected,
        "negative_distance_fail_closed": bad_negative_dist_rejected,
    }
    print(json.dumps(summary, indent=2, sort_keys=True))
    if not (report.passed and bad_extragalactic_rejected and bad_negative_dist_rejected):
        return 1
    return 0


def live_fetch(args: argparse.Namespace, *, root: Path = ROOT) -> int:
    """Opt-in LIVE fetch of arXiv:2506.13459 + ESA/ARI Gaia DR3 TAP cross-match."""
    git_sha, git_head = git_state(root)
    if not _CLEAN_GIT_SHA_RE.match(git_sha) and not args.allow_dirty:
        print(
            f"Refusing live --fetch from non-clean git tree (git_sha={git_sha!r}). "
            "Commit cleanly first (or pass --allow-dirty for a non-promotable smoke test).",
            file=sys.stderr,
        )
        return 1

    cache_dir: Path = args.cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    raw_tar_path = cache_dir / f"arxiv_{ARXIV_ID}.tar.gz"
    manifest: dict[str, Any] = {
        "kind": KIND,
        "arxiv_id": ARXIV_ID,
        "endpoint": args.endpoint,
        "code_git_sha": git_sha,
        "code_git_head": git_head,
        "fetched_at_utc": datetime.now(UTC).isoformat(),
        "files": {},
    }
    if not raw_tar_path.is_file():
        blob = _http_get_bytes(ARXIV_SOURCE_URL)
        raw_tar_path.write_bytes(blob)
    else:
        blob = raw_tar_path.read_bytes()
    manifest["files"][raw_tar_path.name] = hashlib.sha256(blob).hexdigest()

    tex_chunks: list[str] = []
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tf:
            for member in tf.getmembers():
                if member.isfile() and member.name.endswith(".tex"):
                    fh = tf.extractfile(member)
                    if fh is not None:
                        tex_chunks.append(fh.read().decode("utf-8", errors="replace"))
    except tarfile.TarError:
        tex_chunks.append(blob.decode("utf-8", errors="replace"))

    parsed = parse_barrett_2025_latex_table("\n".join(tex_chunks))
    analyzed_rows: list[dict[str, Any]] = parsed["analyzed_rows"]

    # Unique analyzed host stars in deterministic order.
    seen_hosts: set[str] = set()
    unique_hosts: list[tuple[str, float, float, float]] = []
    for item in analyzed_rows:
        host = item["host_target_name"]
        if host not in seen_hosts:
            seen_hosts.add(host)
            unique_hosts.append((host, item["distance_pc"], item["ra_deg"], item["dec_deg"]))

    gaia_cache_path = cache_dir / f"gaia_dr3_resolutions_{args.endpoint}.json"
    gaia_raw_path = cache_dir / f"gaia_dr3_tap_reply_{args.endpoint}.csv"
    if gaia_cache_path.is_file() and gaia_raw_path.is_file():
        gaia_cache: dict[str, dict[str, Any]] = json.loads(gaia_cache_path.read_text("utf-8"))
        gaia_raw_bytes = gaia_raw_path.read_bytes()
    else:
        gaia_cache, _adql, gaia_raw_bytes = _query_gaia_batch_cones(args.endpoint, unique_hosts)
        gaia_raw_path.write_bytes(gaia_raw_bytes)
        gaia_cache_path.write_text(
            json.dumps(gaia_cache, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    manifest["files"][gaia_raw_path.name] = hashlib.sha256(gaia_raw_bytes).hexdigest()
    manifest["files"][gaia_cache_path.name] = hashlib.sha256(
        gaia_cache_path.read_bytes()
    ).hexdigest()
    (cache_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    raw_rows: list[RawParkesRow] = []
    for item in analyzed_rows:
        host = item["host_target_name"]
        gid = gaia_cache[host]["gaia_dr3_source_id"]
        raw_rows.append(
            RawParkesRow(
                target_name=item["target_name"],
                session_id=item["session_id"],
                beam_id=item["beam_id"],
                ra_deg=float(item["ra_deg"]),
                dec_deg=float(item["dec_deg"]),
                distance_pc=float(item["distance_pc"]),
                dist_source="barrett_2025_table1",
                n_pol=int(item["n_pol"]),
                integration_time_s=PARKES_UWL_DEFAULT_INT_S,
                sefd_jy=PARKES_UWL_DEFAULT_SEFD_JY,
                channel_bandwidth_hz=PARKES_UWL_CHANNEL_BW_HZ,
                snr_threshold=PARKES_UWL_SNR_THRESHOLD,
                epoch_utc=str(item["epoch_utc"]),
                printed_eirp_min_w=float(item["printed_eirp_min_w"]),
                gaia_dr3_source_id=str(gid),
            )
        )

    ledger_doc, catalog_rows = build_ledger_and_catalog(
        raw_rows,
        data_tier="published_catalog",
        code_git_sha=git_sha if _CLEAN_GIT_SHA_RE.match(git_sha) else None,
        source_citation=SOURCE_CITATION,
    )
    physics_report = verify_physics_integrity(ledger_doc)
    bl692_overlap = _compute_bl692_overlap(catalog_rows, root=root)

    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    receipt = {
        "kind": KIND,
        "status": "ok" if physics_report.passed else "failed_physics_check",
        "data_tier": "published_catalog",
        "code_git_sha": git_sha,
        "code_git_head": git_head,
        "arxiv_id": ARXIV_ID,
        "endpoint": args.endpoint,
        "table1_counts": parsed["table1_counts"],
        "excluded_corrupt_targets": parsed["excluded_corrupt_targets"],
        "bl692_overlap": bl692_overlap,
        "physics_integrity": physics_report.as_dict(),
        "cache_manifest": manifest,
        "gaia_resolutions": gaia_cache,
        "sensitivity_ledger": ledger_doc,
        "catalog_rows": catalog_rows,
    }
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_path = out_dir / f"parkes_uwl_{ts}.json"
    out_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"Wrote live fetch receipt -> {out_path.as_posix()} "
        f"(stars={len(catalog_rows)}, sessions={parsed['table1_counts']['n_analyzed_sessions']}, "
        f"physics_passed={physics_report.passed}, "
        f"bl692_overlaps={bl692_overlap['n_gaia_dr3_id_overlaps']})"
    )
    return 0 if receipt["status"] == "ok" else 1


def promote(
    receipt_path: Path,
    *,
    out_catalog: Path = DEFAULT_CATALOG_OUT,
    out_ledger: Path = DEFAULT_LEDGER_OUT,
    out_survey: Path = DEFAULT_SURVEY_OUT,
    root: Path = ROOT,
) -> int:
    """100% offline promotion from a verified live fetch receipt into catalog + ledger + survey."""
    if not receipt_path.is_file():
        print(f"Refusing to promote: receipt {receipt_path} does not exist", file=sys.stderr)
        return 1
    raw = receipt_path.read_bytes()
    rec = json.loads(raw.decode("utf-8"))
    problems: list[str] = []

    if rec.get("kind") != KIND:
        problems.append(f"unexpected receipt kind {rec.get('kind')!r} (expected {KIND!r})")
    if rec.get("status") != "ok":
        problems.append(f"receipt status {rec.get('status')!r} is not 'ok'")
    tier = rec.get("data_tier")
    if tier not in ("published_catalog", "reproduced_archive"):
        problems.append(
            f"data_tier {tier!r} cannot be promoted (synthetic_proxy receipts are never promotable)"
        )
    git_sha = str(rec.get("code_git_sha", ""))
    if not _CLEAN_GIT_SHA_RE.match(git_sha):
        problems.append(f"code_git_sha {git_sha!r} is not a clean 40-hex commit")

    ledger_doc = rec.get("sensitivity_ledger")
    catalog_rows = rec.get("catalog_rows")
    if not isinstance(ledger_doc, dict):
        problems.append("receipt missing 'sensitivity_ledger' object")
    if not isinstance(catalog_rows, list) or not catalog_rows:
        problems.append("receipt missing non-empty 'catalog_rows' list")

    report: PhysicsIntegrityReport | None = None
    if isinstance(ledger_doc, dict):
        if ledger_doc.get("data_tier") not in ("published_catalog", "reproduced_archive"):
            problems.append(
                f"sensitivity_ledger data_tier {ledger_doc.get('data_tier')!r} is not promotable"
            )
        report = verify_physics_integrity(ledger_doc)
        if not report.passed:
            problems.extend(report.failures)
        if len(sensitivity_ledger_bytes(ledger_doc)) >= SENSITIVITY_LEDGER_MAX_BYTES:
            problems.append("sensitivity ledger exceeds 5 MB limit")

    if problems or ledger_doc is None or catalog_rows is None or report is None:
        print("Refusing to promote: " + "; ".join(problems), file=sys.stderr)
        return 1

    csv_bytes = catalog_csv_bytes(catalog_rows)
    if len(csv_bytes) >= SENSITIVITY_LEDGER_MAX_BYTES:
        print("Refusing to promote: catalog CSV exceeds 5 MB limit", file=sys.stderr)
        return 1
    ledger_bytes = sensitivity_ledger_bytes(ledger_doc)

    out_catalog.parent.mkdir(parents=True, exist_ok=True)
    out_ledger.parent.mkdir(parents=True, exist_ok=True)
    out_survey.parent.mkdir(parents=True, exist_ok=True)

    out_catalog.write_bytes(csv_bytes)
    out_ledger.write_bytes(ledger_bytes)

    catalog_sha = hashlib.sha256(csv_bytes).hexdigest()
    ledger_sha = hashlib.sha256(ledger_bytes).hexdigest()

    def _rel(p: Path) -> str:
        try:
            return p.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return p.as_posix()

    ep_key = str(rec.get("endpoint") or "esa")
    ep_url = TAP_ENDPOINTS.get(ep_key, TAP_ENDPOINTS["esa"])["url"]
    out_provenance = out_catalog.with_suffix(".provenance.json")
    provenance_doc: dict[str, Any] = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "data_tier": tier,
        "code_git_sha": git_sha,
        "pointing_group_id": POINTING_GROUP_ID,
        "output_csv": _rel(out_catalog),
        "output_sha256": catalog_sha,
        "sensitivity_ledger_path": _rel(out_ledger),
        "sensitivity_ledger_sha256": ledger_sha,
        "row_count": len(catalog_rows),
        "column_data_tiers": {
            "published_catalog": [
                "target_name",
                "ra_deg",
                "dec_deg",
                "dist_pc",
                "dist_source",
                "pointing_group_id",
                "data_tier",
                "domain_status",
            ],
            "reproduced_archive": ["gaia_dr3_source_id"],
        },
        "sources": {
            "arxiv": ARXIV_SOURCE_URL,
            "gaia": ep_url,
        },
        "arxiv_id": ARXIV_ID,
        "table1_counts": rec.get("table1_counts"),
        "excluded_corrupt_targets": rec.get("excluded_corrupt_targets") or [],
        "bl692_overlap": rec.get("bl692_overlap"),
        "physics_integrity": report.as_dict(),
    }
    out_provenance.write_text(
        json.dumps(provenance_doc, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    survey_doc: dict[str, Any] = {
        "id": SURVEY_ID,
        "name": "Parkes Murriyang UWL Exoplanet-Eclipse Search (Barrett et al. 2025)",
        "channel": "radio",
        "pointing_group_id": POINTING_GROUP_ID,
        "data_tier": tier,
        "n_targets": len(catalog_rows),
        "observed_detections": 0,
        "frequency_ghz": [PARKES_UWL_FREQ_MIN_MHZ / 1000.0, PARKES_UWL_FREQ_MAX_MHZ / 1000.0],
        "catalog_path": _rel(out_catalog),
        "catalog_sha256": catalog_sha,
        "catalog_provenance_path": _rel(out_provenance),
        "sensitivity_ledger_path": _rel(out_ledger),
        "sensitivity_ledger_sha256": ledger_sha,
        "domain_quarantine_max_pc": DEFAULT_DOMAIN_QUARANTINE_MAX_PC,
        "opt_in_only": True,
        "radio_sensitivity": {
            "data_tier": tier,
            "sefd_jy": PARKES_UWL_DEFAULT_SEFD_JY,
            "snr_threshold": PARKES_UWL_SNR_THRESHOLD,
            "channel_bandwidth_hz": PARKES_UWL_CHANNEL_BW_HZ,
            "integration_time_s": PARKES_UWL_DEFAULT_INT_S,
            "n_pol": 2,
            "beam_fwhm_arcmin": PARKES_UWL_BEAM_FWHM_ARCMIN,
            "drift_rate_range_hz_s": list(PARKES_UWL_DRIFT_RANGE_HZ_S),
            "citation": SOURCE_CITATION,
        },
        "citations": [
            "Barrett et al. 2025, arXiv:2506.13459 (Parkes UWL exoplanet-eclipse search)",
            "Hobbs et al. 2020, PASA 37, e012 (Parkes UWL receiver)",
        ],
    }
    # Validate the generated survey YAML contract before writing.
    Survey.model_validate(survey_doc)
    out_survey.write_text(
        yaml.safe_dump(survey_doc, sort_keys=False),
        encoding="utf-8",
    )
    print(
        f"Promoted catalog -> {out_catalog.as_posix()} ({len(csv_bytes)} bytes, sha256={catalog_sha[:16]}...)"
    )
    print(f"Promoted prov    -> {out_provenance.as_posix()}")
    print(
        f"Promoted ledger  -> {out_ledger.as_posix()} ({len(ledger_bytes)} bytes, sha256={ledger_sha[:16]}...)"
    )
    print(
        f"Promoted survey  -> {out_survey.as_posix()} (opt_in_only=True, n_targets={len(catalog_rows)})"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="100% offline synthetic rehearsal")
    mode.add_argument("--fetch", action="store_true", help="LIVE arXiv + Gaia TAP fetch (v0.5.0b)")
    mode.add_argument("--promote-from", type=Path, default=None, metavar="RECEIPT")
    ap.add_argument("--endpoint", choices=sorted(TAP_ENDPOINTS), default="esa")
    ap.add_argument("--seed", type=int, default=42, help="dry-run fixture seed")
    ap.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    ap.add_argument("--out-catalog", type=Path, default=DEFAULT_CATALOG_OUT)
    ap.add_argument("--out-ledger", type=Path, default=DEFAULT_LEDGER_OUT)
    ap.add_argument("--out-survey", type=Path, default=DEFAULT_SURVEY_OUT)
    ap.add_argument("--sleep", type=float, default=1.0, help="pause between live TAP queries [s]")
    ap.add_argument("--allow-dirty", action="store_true", help="smoke test; never promotable")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.promote_from is not None:
        return promote(
            args.promote_from,
            out_catalog=args.out_catalog,
            out_ledger=args.out_ledger,
            out_survey=args.out_survey,
        )
    if args.dry_run:
        return dry_run(args)
    return live_fetch(args)


if __name__ == "__main__":
    raise SystemExit(main())
