#!/usr/bin/env python3
"""Opt-in LIVE experiment (v0.2.3): large-N W3 centroid false alarms at the frozen Gate #1 floor.

Tier-1 archival job ``wise_independent_control_fields``. Gate #1 saw 0/77 withheld 3-sigma
centroid false alarms (95% Clopper-Pearson upper bound 4.68%) and a 2/77 in-sample tail on
its calibration half. This campaign measures >= 1,000 fresh, strictly withheld control stars
against the SAME frozen floor (``sigma_sys`` read from the locked
``data/calibrations/wise_sigma_sys_control.json``, never refitted) to bound or measure the
tail at 3, 4 and 5 sigma. Kernels: ``fermi_desk.models.wise_large_n``.

Measurement: exactly the Gate #1 statistic, the Gaussian-windowed W3 centroid on a 60 arcsec
AllWISE Atlas W3 cutout against the Gaia DR3 position at epoch 2010.5. The AllWISE catalog
position is recorded beside it but is not the statistic (it is a multi-band profile-fit
position ~14x tighter than the W3 image centroid on the locked Gate #1 stars, so it cannot
test a W3 centroid floor). One declared difference from Gate #1: the Atlas tile is the
catalog source's own ``coadd_id`` (Gate #1 took the first IRSA SIA match), which removes one
request per star; the IBE cutout request is otherwise identical.

Sample: seeded patches (default 60, radius 2 deg) whose whole cone lies at |b| > 30 deg,
clear of LMC/SMC/M31, >= 12 deg apart and >= 6 deg from every Gate #1 and unWISE patch
centre, so no cone overlaps a locked one. Controls pass the Gate #1 cuts unchanged
(RUWE < 1.4, W3 SNR in [8, 20], ``cc_flags == '0000'``, ``ext_flg == 0``, no other Gaia DR3
source within 15 arcsec), at most ``--per-patch-cap`` per patch in a seeded order. Any Gaia
DR3 id shared with ``wise_sigma_sys_control.json`` (154 stars) or
``unwise_w3_gate_withheld.json`` (252 stars) raises ``LeakageError``.

Exactly one mode must be chosen:

``--dry-run``
    100% offline. Verifies the five locked artifact SHA-256s, draws the patches and
    re-checks them against the Gate #1 and unWISE patches, prints the exact ADQL and the
    cutout URL scheme, reports the cache state without touching it, and runs the whole
    pipeline in memory on SYNTHETIC cutouts (``synthetic_proxy``). No outbound network
    traffic, no files written.
``--fetch``
    LIVE. Refuses a dirty git tree unless ``--allow-dirty`` (then the receipt can never be
    promoted). Per-patch catalog selections and per-star cutouts are cached under the
    gitignored ``data/cache/wise_large_n/`` with a SHA-256 manifest; an interrupted run
    resumes from the cache and never redraws a patch. Three consecutive failed requests stop
    the run. ``--max-patches`` / ``--max-new-cutouts`` make a transport smoke test whose
    receipt is ``incomplete`` and cannot be promoted.
``--promote-from <receipt.json>``
    Offline. Refuses a dirty ``git_sha``, a synthetic payload, any leakage violation, an
    undersized sample (< 1000 withheld controls) or an output >= 5 MB; otherwise writes
    ``data/calibrations/wise_large_n_false_alarm.json`` (``reproduced_archive``) and prints
    the YAML pin for ``data/surveys/hephaistos_wise_mid_ir.yaml``.

Never imported or run by the offline test suite except through its offline modes; TLS
verification is never disabled. Usage:
    uv run python scripts/run_wise_large_n_controls.py --dry-run
    uv run python scripts/run_wise_large_n_controls.py --fetch
    uv run python scripts/run_wise_large_n_controls.py --promote-from runs/wise_large_n/<r>.json
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import astropy.units as u
import numpy as np
import pandas as pd
import yaml
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.wcs import WCS, FITSFixedWarning

from fermi_desk.errors import FermiDeskError, LeakageError, ProvenanceError
from fermi_desk.inference.engine import canonical_sha256, git_state
from fermi_desk.models import unwise_fits as uf
from fermi_desk.models import wise_large_n as ln
from fermi_desk.queue.store import JOB_DEFINITIONS
from fermi_desk.registry import (
    gate1_prior_patches,
    large_n_bytes,
    load_factor_graph,
    load_sigma_sys_calibration,
    load_unwise_gate,
    seal_large_n,
    sha256_file,
    unwise_prior_patches,
    verify_large_n,
)
from fermi_desk.schemas import (
    WISE_LARGE_N_MAX_BYTES,
    WISE_LARGE_N_MIN_PATCHES,
    WISE_LARGE_N_MIN_WITHHELD,
    WISE_LARGE_N_PATH,
    WiseLargeNFalseAlarmFile,
)

ROOT = Path(__file__).resolve().parents[1]
UA = "fermi-desk-wise-large-n/0.2.3 (MIT)"
IR_SURVEY = "hephaistos_wise_mid_ir"
JOB_ID = "wise_independent_control_fields"
KIND = "wise_large_n_false_alarm"
ARTIFACT_ID = "wise_large_n_false_alarm"
CACHE_DIR = ROOT / "data/cache/wise_large_n"
OUT_DIR = ROOT / "runs/wise_large_n"
OUT_FILE = ROOT / WISE_LARGE_N_PATH
CLAIM = "data/adversary_claims/hephaistos_candidates_d_e.yaml"
PROTOCOL_NAME = "protocol.json"
MANIFEST_NAME = "manifest.json"
# Locked empirical artifacts: verified before anything else, never written by this script.
LOCKED_ARTIFACTS = {
    "data/catalogs/bl_692_targets.csv": (
        "c299d61df3cd5f7eb9f2a28111fbcb1ae0c375a1dc7f219b2e86fdb005716ee2"
    ),
    "data/calibrations/wise_sigma_sys_control.json": (
        "2da2a234ee0ccb07fb571431f5f178e362ff4d9d4f96d4ee878b921916127b7a"
    ),
    "data/calibrations/wise_fits_gate2_withheld.json": (
        "d4818c100b02cea98d5beafcdea66e679c072e5d47e28fe8d3a960f78c64da99"
    ),
    "data/catalogs/bl_gbt_lband_background_summary.json": (
        "eb43b118ab4d0258d9fe20474b73d187cb62a98018b20790b4112f875b0018a9"
    ),
    "data/calibrations/unwise_w3_gate_withheld.json": (
        "b49e997054726bcfebd5b7ba5ca255a4071c3627af9ce7f871eee2799302f238"
    ),
}
LOCKED_SIGMA_SYS = "data/calibrations/wise_sigma_sys_control.json"
LOCKED_UNWISE = "data/calibrations/unwise_w3_gate_withheld.json"
# Yield measured by the v0.2.2b unWISE campaign on 16 patches of the same radius and cuts:
# 581 clean candidates, 33.5% rejected by the isolation cut, i.e. ~24 isolated controls per
# 2 deg patch (12 - 45). 60 patches capped at 24 give ~1,250 controls; 1,000 needs only 16.7
# per patch on average.
DEFAULT_N_PATCHES = 60
DEFAULT_PER_PATCH_CAP = 24
MAX_CONSECUTIVE_FAILURES = 3  # stop querying: a schema / outage error will not fix itself
SYNTHETIC_ID_BASE = 9_000_000_000_000_000_000  # above every real Gaia DR3 source_id
REHEARSAL_OUTLIER_SHIFT = 3.0 * u.arcsec  # injected in the first rehearsal star of 3 patches
REHEARSAL_N_OUTLIERS = 3

ARI_TAP = "https://gaia.ari.uni-heidelberg.de/tap/sync"
IRSA_TAP = "https://irsa.ipac.caltech.edu/TAP/sync"
IBE_ATLAS = "https://irsa.ipac.caltech.edu/ibe/data/wise/allwise/p3am_cdd/"
ALLOWED_URL_PREFIXES = (ARI_TAP, IRSA_TAP, IBE_ATLAS)
COADD_RE = re.compile(r"^\d{4}[pm]\d{3}_ac51$")
# The Gate #1 control-population query, unchanged (scripts/run_wise_control_experiment.py).
GAIA_ADQL = (
    "SELECT gs.source_id, gs.ra, gs.dec, gs.l, gs.b, gs.pmra, gs.pmdec, gs.ref_epoch, "
    "gs.parallax, gs.parallax_over_error, gs.bp_rp, gs.phot_g_mean_mag, gs.ruwe, "
    "xm.original_ext_source_id "
    "FROM gaiadr3.gaia_source AS gs "
    "JOIN gaiadr3.allwise_best_neighbour AS xm ON gs.source_id = xm.source_id "
    "WHERE 1 = CONTAINS(POINT('ICRS', gs.ra, gs.dec), CIRCLE('ICRS', {ra:.6f}, {dec:.6f}, {r:.4f})) "
    "AND gs.parallax > 3.3333 AND gs.parallax_over_error > 10 AND gs.bp_rp >= 1.84 "
    "AND gs.phot_g_mean_mag BETWEEN 10 AND 16"
)
# Gate #1's AllWISE query plus coadd_id (the Atlas tile) and audit columns for the outlier
# table (W1/W2 magnitudes and the W3 profile-fit chi^2). The WHERE clause is unchanged.
ALLWISE_ADQL = (
    "SELECT designation, ra, dec, w1mpro, w2mpro, w3snr, w3mpro, w3sigmpro, w3rchi2, cc_flags, "
    "ext_flg, nb, na, ph_qual, coadd_id FROM allwise_p3as_psd WHERE CONTAINS(POINT('ICRS', ra, "
    "dec), CIRCLE('ICRS', {ra:.6f}, {dec:.6f}, {r:.4f})) = 1 "
    "AND w3snr >= {snr_lo:g} AND w3snr <= {snr_hi:g}"
)
ISOLATION_ADQL = (
    "SELECT source_id, phot_g_mean_mag FROM gaiadr3.gaia_source WHERE 1 = CONTAINS("
    "POINT('ICRS', ra, dec), CIRCLE('ICRS', {ra:.7f}, {dec:.7f}, {r:.7f}))"
)
CUTOUT_URL_TEMPLATE = (
    IBE_ATLAS + "{coadd2}/{coadd4}/{coadd_id}/{coadd_id}-w3-int-3.fits"
    "?center={ra},{dec}&size=60arcsec&gzip=false"
)
ENDPOINTS = {
    "gaia_tap": {
        "url": ARI_TAP,
        "label": "ARI Heidelberg Gaia TAP (gaiadr3.gaia_source, gaiadr3.allwise_best_neighbour)",
        "verified_note": "cone, best-neighbour join and isolation queries used unchanged by "
        "Gate #1 (b02ec7df820d), v0.2.1 (9f3740ee71b0) and v0.2.2b (9c91244c2cea)",
    },
    "allwise_tap": {
        "url": IRSA_TAP,
        "label": "NASA/IPAC IRSA TAP (allwise_p3as_psd)",
        "verified_note": "the Gate #1 query; coadd_id was returned live for every row in "
        "v0.2.2b. w1mpro, w2mpro and w3rchi2 are AllWISE Source Catalog columns first "
        "requested by this script: a rejected column fails the first patch query and trips the "
        "circuit breaker before any control is selected",
    },
    "atlas_cutout": {
        "service": "NASA/IPAC IRSA IBE cutouts of AllWISE Atlas W3 intensity coadds "
        "(-w3-int-3.fits), 60 arcsec, native 1.375 arcsec pixels",
        "url_template": CUTOUT_URL_TEMPLATE,
        "tile_choice": "the coadd_id of the star's own AllWISE catalog row (Gate #1 took the "
        "first IRSA SIA match; in tile overlaps the two can differ)",
        "verified_note": "the cutout request (?center=&size=60arcsec&gzip=false) is the Gate #1 "
        "/ Gate #2 request. The tile path p3am_cdd/<id[:2]>/<id[:4]>/<id>/<id>-w3-int-3.fits "
        "reproduces all 154 Atlas URLs that IRSA SIA returned for the locked Gate #1 controls",
    },
}
MEASUREMENT = {
    "statistic": "angular offset of the Gaussian-windowed W3 centroid from the Gaia DR3 "
    "position propagated to the AllWISE mean epoch (the Gate #1 measurement)",
    "image": "AllWISE Atlas W3 intensity coadd, 60 arcsec cutout, native 1.375 arcsec pixels",
    "w3_fwhm_arcsec": ln.W3_FWHM.to_value(u.arcsec),
    "atlas_pixel_arcsec": ln.ATLAS_PIXEL_SCALE.to_value(u.arcsec),
    "allwise_mean_epoch_yr": ln.ALLWISE_MEAN_EPOCH_YR,
    "centroid": f"window sigma FWHM / 2.355, {ln.CENTROID_ITERATIONS} iterations, steps clipped "
    "to +-1 pixel, median-subtracted cutout (fermi_desk.models.wise_large_n.windowed_centroid)",
    "sigma_stat": "FWHM / (2.355 * w3snr) per axis (Ren et al. 2026 eq. 1); w3snr is the "
    "AllWISE catalog value",
    "normalized_offset": "r / sqrt(sigma_stat^2 + sigma_sys^2), unit Rayleigh under the null",
    "sigma_levels": "k-sigma screen flags r / sigma_tot > sqrt(-2 ln p_k); p_3 = 0.0027 (the "
    "frozen Gate #1 constant), p_4 and p_5 = 2 (1 - Phi(k))",
    "not_the_statistic": "allwise_catalog_offset_arcsec (multi-band profile-fit catalog "
    "position vs Gaia) is stored per star for auditing only",
    "differences_from_gate1": [
        "Atlas tile from the catalog row's coadd_id instead of the first IRSA SIA match",
        "the WCS pixel scale must be 1.375 arcsec and the cutout must contain every pixel "
        "within 3 FWHM of the star (geometric checks, independent of the centroid)",
        "a centroid that leaves the cutout is counted (centroid_diverged) and enters the "
        "conservative false-alarm rows; Gate #1 dropped such a star silently",
    ],
}
CAVEATS = [
    "epoch propagation uses proper motion only (no parallax / RV terms); the AllWISE mean "
    "epoch is taken as 2010.5 for every source (the Gate #1 approximation)",
    "sigma_stat uses the Ren et al. 2026 eq. 1 form FWHM / (2.355 SNR); any departure of the "
    "real windowed-centroid noise from it was absorbed into the Gate #1 floor and is assumed "
    "unchanged here",
    "the floor was measured on AllWISE Atlas W3 coadds, whose resampling kernel smooths the "
    "PSF (13.69 arcsec empirical FWHM in Gate #2); this campaign uses the same coadds, so the "
    "result bounds the Atlas centroid screen, not an unsmoothed-coadd screen",
    "controls are isolated Gaia-clean M dwarfs at W3 SNR 8 - 20: 'false alarm' means a flagged "
    "star with no Gaia DR3 neighbour within 15 arcsec. An optically unseen W3 background "
    "source is a real blend the screen is meant to catch, and is counted as a false alarm",
    "the Gate #1 floor was fitted at |b| > 20 deg; this sample is at |b| > 30 deg",
    "the 4- and 5-sigma rows have nominal rates of 6.3e-5 and 5.7e-7: with ~1e3 stars their "
    "expected counts are 0.08 and 0.0007, so they detect a heavy tail but cannot confirm a "
    "Rayleigh one",
    "stars whose cutout was unusable (non-finite core, truncated tile edge) are dropped "
    "before any offset is measured and are listed in fetch.failures",
    "the realized-information block compares against an EIG registered for 200,000 control "
    "stars and an end-to-end false-positive rate; the campaign measures one screen's 3-sigma "
    "rate on ~1e3 stars, so the two are reported side by side and never equated",
]
DESCRIPTION = (
    "Sprint 4 (v0.2.3): large-N W3 centroid false-alarm campaign. Gaussian-windowed W3 "
    "centroids on AllWISE Atlas cutouts of fresh isolated Gaia DR3 M dwarfs in |b| > 30 deg "
    "patches sharing no patch and no star with Gate #1 or the unWISE gate, evaluated strictly "
    "out of sample against the frozen Gate #1 sigma_sys (never refitted); 3-, 4- and 5-sigma "
    "false-alarm counts with exact intervals and Rayleigh tail diagnostics."
)


class LiveFetchError(RuntimeError):
    pass


_NETWORK_ALLOWED = False  # set True only inside --fetch


class Clock:
    """UTC timestamps that strictly increase (two stamps of one run are never equal)."""

    def __init__(self) -> None:
        self._last: datetime | None = None

    def __call__(self) -> str:
        now = datetime.now(UTC)
        if self._last is not None and now <= self._last:
            now = self._last + timedelta(microseconds=1)
        self._last = now
        return now.isoformat()


# ---------------------------------------------------------------- locked inputs
class Locked(NamedTuple):
    """Everything read (never written) from the locked Gate #1 and unWISE artifacts."""

    calibration: object  # registry.SigmaSysCalibration
    unwise: object  # registry.UnwiseGateResult
    gate1_patches: ln.PriorPatches
    unwise_patches: ln.PriorPatches
    gate1_ids: list[str]
    unwise_ids: list[str]
    sigma_sys: u.Quantity
    gate1_withheld: tuple[int, int]  # (n stars, n flagged) of the Gate #1 withheld half
    calibration_rates: dict[str, float]
    predicted_n_control_stars: int
    artifacts: dict


def load_locked(root: Path = ROOT) -> Locked:
    """Verify the five locked SHA-256s and load both prior samples (ProvenanceError on drift)."""
    for rel, want in LOCKED_ARTIFACTS.items():
        got = sha256_file(root / rel)
        if got != want:
            raise ProvenanceError(f"locked artifact {rel} changed: sha256 {got} != {want}")
    graph = load_factor_graph(root)
    survey = graph.surveys[IR_SURVEY]
    cal = load_sigma_sys_calibration(survey, root)
    if cal is None or cal.path != LOCKED_SIGMA_SYS:
        raise ProvenanceError(f"{IR_SURVEY} no longer pins {LOCKED_SIGMA_SYS}")
    unwise = load_unwise_gate(survey, root)
    if unwise is None or unwise.path != LOCKED_UNWISE:
        raise ProvenanceError(f"{IR_SURVEY} no longer pins {LOCKED_UNWISE}")
    fa = cal.stats["withheld"]["out_of_sample_false_alarm_at_calibrated_floor"]
    job = next(j for j in JOB_DEFINITIONS if j.job_id == JOB_ID)
    return Locked(
        cal,
        unwise,
        gate1_prior_patches(cal),
        unwise_prior_patches(unwise.record),
        [str(int(c.gaia_dr3_source_id)) for c in cal.record.controls],
        [str(c.gaia_dr3_source_id) for c in unwise.record.sample.controls],
        cal.sigma_sys,
        (int(fa["n_stars"]), int(fa["n_flagged"])),
        {c.id: float(c.false_positive_rate) for c in survey.infrared.calibrations},
        int(job.parameters["n_control_stars"]),
        dict(LOCKED_ARTIFACTS),
    )


def protocol(args: argparse.Namespace) -> dict:
    """Every setting that defines the sample and the frozen method (compared on resume)."""
    return {
        "rule_version": ln.RULE_VERSION,
        "seed": args.seed,
        "n_patches": args.n_patches,
        "per_patch_cap": args.per_patch_cap,
        "patch_radius_deg": args.patch_radius_deg,
        "min_abs_b_deg": args.min_abs_b,
        "min_prior_separation_deg": args.min_prior_separation_deg,
        "min_patch_separation_deg": args.min_patch_separation_deg,
        "w3_snr_min": args.w3_snr_min,
        "w3_snr_max": args.w3_snr_max,
        "ruwe_max": args.ruwe_max,
        "isolation_arcsec": args.isolation_arcsec,
        "n_boot": args.n_boot,
    }


def control_cuts(args: argparse.Namespace) -> uf.ControlCuts:
    return uf.ControlCuts(
        min_abs_b=args.min_abs_b * u.deg,
        ruwe_max=args.ruwe_max,
        w3snr_min=args.w3_snr_min,
        w3snr_max=args.w3_snr_max,
        isolation=args.isolation_arcsec * u.arcsec,
    )


def _layout_kw(args: argparse.Namespace) -> dict:
    return {
        "min_abs_b": args.min_abs_b * u.deg,
        "min_prior_separation": args.min_prior_separation_deg * u.deg,
        "min_patch_separation": args.min_patch_separation_deg * u.deg,
    }


def draw_patches(args: argparse.Namespace, locked: Locked) -> tuple[list[dict], int, dict]:
    """Patches for ``args.seed`` plus the independent re-check against both prior samples."""
    patches, draws = ln.choose_large_n_patches(
        args.seed,
        locked.gate1_patches,
        locked.unwise_patches,
        n_patches=args.n_patches,
        radius=args.patch_radius_deg * u.deg,
        **_layout_kw(args),
    )
    audit = ln.patch_layout_audit(
        patches, locked.gate1_patches, locked.unwise_patches, **_layout_kw(args)
    )
    return patches, draws, audit


def patch_adql(patch: dict, args: argparse.Namespace) -> tuple[str, str]:
    ra, dec, r = patch["ra_deg"], patch["dec_deg"], patch["radius_deg"]
    return (
        GAIA_ADQL.format(ra=ra, dec=dec, r=r),
        ALLWISE_ADQL.format(ra=ra, dec=dec, r=r, snr_lo=args.w3_snr_min, snr_hi=args.w3_snr_max),
    )


def cutout_url(coadd_id: str, ra_deg: float, dec_deg: float) -> str:
    """IBE cutout URL of the Atlas W3 tile ``coadd_id`` (LiveFetchError on a malformed id)."""
    if not isinstance(coadd_id, str) or not COADD_RE.match(coadd_id):
        raise LiveFetchError(f"unexpected AllWISE coadd_id {coadd_id!r}")
    return CUTOUT_URL_TEMPLATE.format(
        coadd2=coadd_id[:2], coadd4=coadd_id[:4], coadd_id=coadd_id, ra=ra_deg, dec=dec_deg
    )


# ------------------------------------------------------------------------ HTTP
def _http(url: str, data: bytes | None = None, timeout: int = 300, tries: int = 3) -> bytes:
    if not _NETWORK_ALLOWED:
        raise LiveFetchError("network access attempted outside --fetch (dry-run guard)")
    if not url.startswith(ALLOWED_URL_PREFIXES):
        raise LiveFetchError(f"refusing non-allowlisted URL {url!r}")
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA})
    host = urllib.parse.urlparse(url).netloc
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode("utf-8", errors="replace")
            if exc.code < 500 or attempt == tries:
                raise LiveFetchError(f"{host}: HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt == tries:
                raise LiveFetchError(f"{host}: {exc}") from exc
        time.sleep(5.0 * attempt)
    raise AssertionError("unreachable")


def _tap_csv(endpoint: str, adql: str) -> pd.DataFrame:
    body = urllib.parse.urlencode(
        {"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": adql}
    ).encode()
    text = _http(endpoint, body).decode("utf-8", errors="replace")
    if text.lstrip().startswith("<"):  # VOTable error document or an HTML page
        raise LiveFetchError(f"non-CSV TAP reply from {endpoint}: " + " ".join(text[:300].split()))
    text_columns = ("source_id", "cc_flags", "ph_qual", "coadd_id", "designation")
    return pd.read_csv(io.StringIO(text), dtype=dict.fromkeys(text_columns, str))


def _num(v: object) -> float:
    return 0.0 if pd.isna(v) else float(v)


def _opt(v: object, cast: type = float) -> float | int | None:
    return None if pd.isna(v) else cast(v)


def propagate(row: dict) -> tuple[float, float]:
    """Gaia position at the AllWISE mean epoch (proper motion only), as in Gate #1."""
    dt = ln.ALLWISE_MEAN_EPOCH_YR - float(row["ref_epoch"])
    dec = float(row["dec_deg"]) + _num(row["pmdec"]) * dt / 3.6e6
    ra = float(row["ra_deg"]) + _num(row["pmra"]) * dt / 3.6e6 / math.cos(
        math.radians(float(row["dec_deg"]))
    )
    return ra, dec


# -------------------------------------------------------------------- archives
class LiveArchive:
    """ARI Gaia TAP, IRSA AllWISE TAP and IRSA IBE Atlas cutouts (``--fetch`` only)."""

    data_tier = "reproduced_archive"
    label = "live archives (ARI Gaia TAP, IRSA AllWISE TAP, IRSA IBE Atlas cutouts)"

    def __init__(self, sleep: float, clock: Clock) -> None:
        self.sleep, self.clock, self.log = sleep, clock, []

    def _query(self, endpoint: str, adql: str, **meta: object) -> pd.DataFrame:
        df = _tap_csv(endpoint, adql)
        self.log.append(
            {
                "endpoint": endpoint,
                "queried_at_utc": self.clock(),
                "adql_sha256": hashlib.sha256(adql.encode()).hexdigest(),
                "n_rows": len(df),
                **meta,
            }
        )
        time.sleep(self.sleep)
        return df

    def candidates(self, patch: dict, args: argparse.Namespace) -> tuple[list[dict], dict]:
        g_adql, a_adql = patch_adql(patch, args)
        pid = patch["patch_id"]
        gaia = self._query(ARI_TAP, g_adql, patch_id=pid, role="gaia_m_dwarfs")
        wise = self._query(IRSA_TAP, a_adql, patch_id=pid, role="allwise_w3_band")
        wise = wise.rename(columns={"ra": "ra_aw", "dec": "dec_aw"})
        m = gaia.merge(wise, left_on="original_ext_source_id", right_on="designation", how="inner")
        rows = [
            {
                "gaia_dr3_source_id": str(r.source_id),
                "allwise": str(r.designation),
                "coadd_id": None if pd.isna(r.coadd_id) else str(r.coadd_id),
                "ra_deg": float(r.ra),
                "dec_deg": float(r.dec),
                "ra_allwise_deg": float(r.ra_aw),
                "dec_allwise_deg": float(r.dec_aw),
                "l_deg": float(r.l),
                "b_deg": float(r.b),
                "pmra": _num(r.pmra),
                "pmdec": _num(r.pmdec),
                "ref_epoch": float(r.ref_epoch),
                "parallax_mas": float(r.parallax),
                "bp_rp": float(r.bp_rp),
                "phot_g_mean_mag": float(r.phot_g_mean_mag),
                "ruwe": float(r.ruwe),
                "w3snr": float(r.w3snr),
                "w3mpro": float(r.w3mpro),
                "w3rchi2": _opt(r.w3rchi2),
                "w1mpro": _opt(r.w1mpro),
                "w2mpro": _opt(r.w2mpro),
                "nb": _opt(r.nb, int),
                "na": _opt(r.na, int),
                "cc_flags": str(r.cc_flags),
                "ext_flg": int(r.ext_flg),
            }
            for r in m.itertuples(index=False)
        ]
        meta = {"gaia_m_dwarfs_in_cone": len(gaia), "allwise_w3_band_rows_in_cone": len(wise)}
        return rows, meta

    def n_neighbours(self, row: dict, radius: u.Quantity) -> int:
        adql = ISOLATION_ADQL.format(ra=row["ra_deg"], dec=row["dec_deg"], r=radius.to_value(u.deg))
        df = self._query(
            ARI_TAP, adql, role="isolation", gaia_dr3_source_id=row["gaia_dr3_source_id"]
        )
        return int((df["source_id"].astype(str) != row["gaia_dr3_source_id"]).sum())

    def cutout(self, control: dict) -> tuple[bytes, str]:
        url = cutout_url(
            control["coadd_id"],
            control["gaia_ra_epoch_wise_deg"],
            control["gaia_dec_epoch_wise_deg"],
        )
        data = _http(url)
        time.sleep(self.sleep)
        return data, url


def pack_cutout(img: np.ndarray, wcs: WCS) -> bytes:
    """A FITS file in the layout of an IBE Atlas cutout (TAN WCS with a CD matrix)."""
    header = fits.Header()
    header["CTYPE1"], header["CTYPE2"] = "RA---TAN", "DEC--TAN"
    header["CRVAL1"], header["CRVAL2"] = (float(v) for v in wcs.wcs.crval)
    header["CRPIX1"], header["CRPIX2"] = (float(v) for v in wcs.wcs.crpix)
    cd = np.asarray(wcs.wcs.cd, float)
    header["CD1_1"], header["CD1_2"] = float(cd[0, 0]), float(cd[0, 1])
    header["CD2_1"], header["CD2_2"] = float(cd[1, 0]), float(cd[1, 1])
    buf = io.BytesIO()
    fits.PrimaryHDU(np.asarray(img, np.float32), header).writeto(buf)
    return buf.getvalue()


class SyntheticArchive:
    """Seeded in-memory stand-in for all three archives (``synthetic_proxy``, dry run only).

    Stars are synthetic M-dwarf-like rows with ids above every real Gaia DR3 id, plus a few
    decoys that each fail one cut. Cutouts are Gaussian-PSF stamps whose star is displaced
    from the Gaia position by a registration error drawn at the locked floor; the first star
    of the first ``REHEARSAL_N_OUTLIERS`` patches is displaced by 3 arcsec instead, so the
    tail statistics and the outlier table are exercised on known inputs.
    """

    data_tier = "synthetic_proxy"
    label = "SYNTHETIC in-memory rehearsal (no archive queried)"

    def __init__(self, seed: int, per_patch: int, sigma_sys: u.Quantity) -> None:
        self.seed, self.per_patch = int(seed), int(per_patch)
        self.sigma_sys = sigma_sys
        self.log: list[dict] = []
        self._neighbours: dict[str, int] = {}
        self._outliers: set[str] = set()

    def _rng(self, *stream: int) -> np.random.Generator:
        return np.random.default_rng(np.random.SeedSequence([self.seed, 0x53594E, *stream]))

    def candidates(self, patch: dict, args: argparse.Namespace) -> tuple[list[dict], dict]:
        index = int(patch["patch_id"][1:]) - 1
        rng = self._rng(1, index)
        decoys = ({"ruwe": 1.9}, {"cc_flags": "h000"}, {"ext_flg": 1}, {"_neighbours": 1})
        rows = []
        for i in range(self.per_patch + len(decoys)):
            b = patch["b_deg"] + float(rng.uniform(-1.0, 1.0))
            lon = patch["l_deg"] + float(rng.uniform(-1.0, 1.0)) / math.cos(math.radians(b))
            icrs = SkyCoord(l=lon * u.deg, b=b * u.deg, frame="galactic").icrs
            sid = str(SYNTHETIC_ID_BASE + 1000 * (index + 1) + i)
            row = {
                "gaia_dr3_source_id": sid,
                "allwise": f"SYNTHETIC-{sid}",
                "coadd_id": f"{index:04d}p000_ac51",
                "ra_deg": float(icrs.ra.deg),
                "dec_deg": float(icrs.dec.deg),
                "ra_allwise_deg": float(icrs.ra.deg),
                "dec_allwise_deg": float(icrs.dec.deg) + 0.05 / 3600.0,
                "l_deg": lon % 360.0,
                "b_deg": b,
                "pmra": 0.0,
                "pmdec": 0.0,
                "ref_epoch": 2016.0,
                "parallax_mas": float(rng.uniform(3.5, 20.0)),
                "bp_rp": float(rng.uniform(1.9, 3.0)),
                "phot_g_mean_mag": float(rng.uniform(11.0, 15.5)),
                "ruwe": float(rng.uniform(0.9, 1.2)),
                "w3snr": float(rng.uniform(args.w3_snr_min, args.w3_snr_max)),
                "w3mpro": float(rng.uniform(10.0, 11.5)),
                "w3rchi2": float(rng.uniform(0.8, 1.2)),
                "w1mpro": float(rng.uniform(9.0, 11.0)),
                "w2mpro": float(rng.uniform(9.0, 11.0)),
                "nb": 1,
                "na": 0,
                "cc_flags": "0000",
                "ext_flg": 0,
            }
            fail = decoys[i - self.per_patch] if i >= self.per_patch else {}
            self._neighbours[sid] = int(fail.get("_neighbours", 0))
            row.update({k: v for k, v in fail.items() if not k.startswith("_")})
            rows.append(row)
        g_adql, a_adql = patch_adql(patch, args)
        for adql, role in ((g_adql, "gaia_m_dwarfs"), (a_adql, "allwise_w3_band")):
            self.log.append(
                {
                    "endpoint": "SYNTHETIC",
                    "adql_sha256": hashlib.sha256(adql.encode()).hexdigest(),
                    "n_rows": len(rows),
                    "patch_id": patch["patch_id"],
                    "role": role,
                }
            )
        return rows, {
            "gaia_m_dwarfs_in_cone": len(rows),
            "allwise_w3_band_rows_in_cone": len(rows),
        }

    def n_neighbours(self, row: dict, radius: u.Quantity) -> int:
        return self._neighbours[row["gaia_dr3_source_id"]]

    def mark_outliers(self, controls: Sequence[dict]) -> None:
        """Choose the injected outliers: the lowest-id selected star of the first patches."""
        by_patch: dict[str, list[str]] = {}
        for c in controls:
            by_patch.setdefault(c["patch_id"], []).append(c["gaia_dr3_source_id"])
        for pid in sorted(by_patch)[:REHEARSAL_N_OUTLIERS]:
            self._outliers.add(min(by_patch[pid], key=int))

    def cutout(self, control: dict) -> tuple[bytes, str]:
        sid = control["gaia_dr3_source_id"]
        rng = self._rng(2, int(sid) % 2**31)
        if sid in self._outliers:
            angle = float(rng.uniform(0.0, 2.0 * math.pi))
            r = REHEARSAL_OUTLIER_SHIFT.to_value(u.arcsec)
            shift = np.array([r * math.sin(angle), r * math.cos(angle)]) * u.arcsec
        else:
            shift = rng.normal(0.0, self.sigma_sys.to_value(u.arcsec), 2) * u.arcsec
        ra, dec = control["gaia_ra_epoch_wise_deg"], control["gaia_dec_epoch_wise_deg"]
        img, wcs = ln.synthetic_atlas_cutout(
            rng, ra * u.deg, dec * u.deg, float(control["w3snr"]), shift
        )
        url = cutout_url(control["coadd_id"], ra, dec)
        return pack_cutout(img, wcs), "synthetic://" + url.split("://", 1)[1]


# ------------------------------------------------------------------ measurement
def measure(data: bytes, control: dict) -> dict:
    """The Gate #1 centroid measurement on one cutout reply (``CentroidMeasurementError``)."""
    if not data.startswith(b"SIMPLE"):
        raise ln.CentroidMeasurementError("unusable_content", f"cutout is not FITS: {data[:60]!r}")
    with fits.open(io.BytesIO(data)) as hdul, warnings.catch_warnings():
        warnings.simplefilter("ignore", FITSFixedWarning)
        img = np.asarray(hdul[0].data, float)
        wcs = WCS(hdul[0].header)
    return ln.measure_w3_centroid(
        img,
        wcs,
        control["gaia_ra_epoch_wise_deg"] * u.deg,
        control["gaia_dec_epoch_wise_deg"] * u.deg,
    )


# ----------------------------------------------------------------------- cache
class Cache:
    """Per-patch selections and per-star cutouts, with a SHA-256 manifest.

    ``root=None`` keeps everything in memory (dry run: nothing touches the disk). An entry is
    reused only if its bytes still hash to the manifest entry. Patch selections and the
    protocol are written once and never rewritten.
    """

    def __init__(self, root: Path | None) -> None:
        self.root = root
        self._mem: dict[str, bytes] = {}
        if root is not None:
            root.mkdir(parents=True, exist_ok=True)
        raw = self._read(MANIFEST_NAME)
        self.manifest: dict = json.loads(raw) if raw is not None else {}

    def _read(self, name: str) -> bytes | None:
        if self.root is None:
            return self._mem.get(name)
        f = self.root / name
        return f.read_bytes() if f.is_file() else None

    def _write(self, name: str, data: bytes) -> None:
        if self.root is None:
            self._mem[name] = data
        else:
            (self.root / name).write_bytes(data)

    def get(self, name: str) -> tuple[bytes, dict] | None:
        entry, raw = self.manifest.get(name), self._read(name)
        if not entry or raw is None or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            return None
        return raw, entry

    def put(self, name: str, data: bytes, entry: dict, *, once: bool = False) -> dict:
        if once and self._read(name) is not None:
            raise ProvenanceError(f"{name} already exists and is immutable; it is never rewritten")
        entry = {**entry, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        self._write(name, data)
        self.manifest[name] = entry
        self._write(
            MANIFEST_NAME, (json.dumps(self.manifest, indent=1, sort_keys=True) + "\n").encode()
        )
        return entry

    def get_json(self, name: str) -> dict | None:
        hit = self.get(name)
        return None if hit is None else json.loads(hit[0])

    def put_json(self, name: str, obj: dict, entry: dict) -> None:
        data = (json.dumps(obj, indent=1, sort_keys=True) + "\n").encode("utf-8")
        self.put(name, data, entry, once=True)

    @staticmethod
    def patch_name(patch_id: str) -> str:
        return f"patch_{patch_id}.json"

    @staticmethod
    def cutout_name(star_id: str) -> str:
        return f"{star_id}_w3_int.fits"


def cache_report(root: Path) -> str:
    """State of the on-disk cache, read without creating or changing anything."""
    if not root.is_dir():
        return "not created yet"
    manifest = root / MANIFEST_NAME
    entries = json.loads(manifest.read_text("utf-8")).values() if manifest.is_file() else []
    kinds = [e.get("kind") for e in entries]
    return (
        f"exists: {kinds.count('patch')} patch selection(s), {kinds.count('cutout')} cutout(s), "
        f"{PROTOCOL_NAME} {'present' if (root / PROTOCOL_NAME).is_file() else 'absent'}"
    )


# --------------------------------------------------------- stage 1: patch selection
def select_patch(
    archive,
    patch: dict,
    index: int,
    locked: Locked,
    args: argparse.Namespace,
    exclude: set[str],
    clock: Clock,
    git_sha: str,
) -> dict:
    """Catalog stage of ONE patch: cuts, seeded order, isolation, at most the cap.

    A pure function of (seed, patch, archive rows): no image is touched and no other patch
    is consulted, so a patch cached by an interrupted run is exactly what a fresh run draws.
    """
    cuts = control_cuts(args)
    steps = cuts.steps()
    started = clock()
    n_log = len(archive.log)
    rows, meta = archive.candidates(patch, args)
    counts = {**meta, "joined_candidates": len(rows)}
    rows = [r for r in rows if r["gaia_dr3_source_id"] not in exclude]
    counts["after_hephaistos_exclusion"] = len(rows)
    prior = set(locked.gate1_ids) | set(locked.unwise_ids)
    rows = [r for r in rows if r["gaia_dr3_source_id"] not in prior]
    counts["after_prior_sample_exclusion"] = len(rows)
    _, c = uf.apply_control_cuts(rows, cuts)  # neighbours not queried yet: counts only
    counts.update({k: c[k] for k, _ in steps[:-1]})
    pre = sorted(
        (r for r in rows if all(cuts.passes(r)[:-1])), key=lambda r: int(r["gaia_dr3_source_id"])
    )
    rng = np.random.default_rng(np.random.SeedSequence([args.seed, ln.ORDER_STREAM, index]))
    pre = [pre[i] for i in rng.permutation(len(pre))]  # seeded order, not server order
    checked = rejected = 0
    selected: list[dict] = []
    for r in pre:
        if len(selected) >= args.per_patch_cap:
            break
        checked += 1
        if archive.n_neighbours(r, cuts.isolation) > 0:
            rejected += 1
            continue
        selected.append({**r, "n_gaia_neighbours": 0, "patch_id": patch["patch_id"]})
    counts.update(
        isolation_checked=checked,
        rejected_gaia_neighbour_within_isolation=rejected,
        selected_controls=len(selected),
        unexamined_candidates=len(pre) - checked,
    )
    kept, _ = uf.apply_control_cuts(selected, cuts)
    if len(kept) != len(selected):
        raise ProvenanceError("a selected control fails the declared cuts")
    g_adql, a_adql = patch_adql(patch, args)
    return {
        "patch": {
            **patch,
            "gaia_adql": g_adql,
            "allwise_adql": a_adql,
            "cut_counts": counts,
            "catalog_queried_at_utc": [started, clock()],
            "catalog_code_git_sha": git_sha,
        },
        "selected": selected,
        "queries": [
            {k: v for k, v in q.items() if k != "queried_at_utc"} for q in archive.log[n_log:]
        ],
    }


# ----------------------------------------------------------------- the campaign
def _failure(star_id: str, patch_id: str, kind: str, reason: str) -> dict:
    return {
        "gaia_dr3_source_id": star_id,
        "patch_id": patch_id,
        "kind": kind,
        "reason": " ".join(str(reason).split())[:300],
    }


def _check_protocol(cache: Cache, args: argparse.Namespace, git_sha: str, clock: Clock) -> None:
    stored = cache.get_json(PROTOCOL_NAME)
    if stored is None:
        if cache.manifest:
            raise ProvenanceError("the cache holds data but no protocol: refusing to continue")
        cache.put_json(
            PROTOCOL_NAME,
            {"protocol": protocol(args), "code_git_sha": git_sha, "created_at_utc": clock()},
            {"kind": "protocol"},
        )
    elif stored["protocol"] != protocol(args):
        raise ProvenanceError(
            f"{PROTOCOL_NAME} was written under a different protocol; use the original settings "
            "or a new --cache-dir (a sample is never redrawn over an existing cache)"
        )


def run_campaign(
    archive, cache: Cache, locked: Locked, args: argparse.Namespace, git: tuple[str, str]
) -> dict:
    """Patch selections, cutouts, centroids and the out-of-sample evaluation: one receipt."""
    clock = getattr(archive, "clock", None) or Clock()
    _check_protocol(cache, args, git[0], clock)
    patches, draws, audit = draw_patches(args, locked)
    exclude = {
        str(int(c["gaia_dr3_source_id"]))
        for c in yaml.safe_load((ROOT / CLAIM).read_text("utf-8"))["candidates"]
    }
    limit = len(patches) if args.max_patches is None else min(args.max_patches, len(patches))
    print(
        f"[1/3] {len(patches)} patches (seed {args.seed}, {draws} draws); catalog stage "
        f"({archive.label}) ..."
    )
    done: list[dict] = []
    patch_failures: list[dict] = []
    consecutive = 0
    aborted = False
    for index, patch in enumerate(patches[:limit]):
        name = cache.patch_name(patch["patch_id"])
        stored = cache.get_json(name)
        if stored is None:
            if aborted:
                patch_failures.append(
                    {"patch_id": patch["patch_id"], "kind": "not_attempted", "reason": "breaker"}
                )
                continue
            try:
                stored = select_patch(archive, patch, index, locked, args, exclude, clock, git[0])
            except LiveFetchError as exc:
                reason = " ".join(str(exc).split())[:300]
                patch_failures.append(
                    {"patch_id": patch["patch_id"], "kind": "transport", "reason": reason}
                )
                consecutive += 1
                print(f"      {patch['patch_id']}: FAILED {reason[:160]}")
                if consecutive >= MAX_CONSECUTIVE_FAILURES:
                    aborted = True
                    print(
                        f"      {consecutive} consecutive failures: no further requests are sent "
                        "in this run (fix the cause, then re-run; finished patches stay cached)",
                        file=sys.stderr,
                    )
                continue
            consecutive = 0
            cache.put_json(name, stored, {"kind": "patch", "patch_id": patch["patch_id"]})
            stored = cache.get_json(name)
        if {k: stored["patch"][k] for k in patch} != patch:
            raise ProvenanceError(f"{name} belongs to a different patch layout")
        done.append(stored)
        print(f"      {patch['patch_id']}: {stored['patch']['cut_counts']}")

    selected = [r for s in done for r in s["selected"]]
    # Hard check on every run: the locked files are read again, never trusted from the cache.
    disjoint = ln.assert_disjoint_from_prior_samples(
        [r["gaia_dr3_source_id"] for r in selected], locked.gate1_ids, locked.unwise_ids
    )
    if hasattr(archive, "mark_outliers"):
        archive.mark_outliers(selected)

    print(f"[2/3] {len(selected)} selected controls; Atlas W3 cutouts and centroids ...")
    controls: list[dict] = []
    failures: list[dict] = []
    consecutive = n_new = 0
    for r in selected:
        sid, pid = r["gaia_dr3_source_id"], r["patch_id"]
        ra, dec = propagate(r)
        c = {**r, "gaia_ra_epoch_wise_deg": ra, "gaia_dec_epoch_wise_deg": dec}
        name = cache.cutout_name(sid)
        hit = cache.get(name)
        if hit is None:
            capped = args.max_new_cutouts is not None and n_new >= args.max_new_cutouts
            if aborted or capped:
                reason = "circuit breaker open" if aborted else "--max-new-cutouts reached"
                failures.append(_failure(sid, pid, "not_attempted", reason))
                continue
            try:
                data, url = archive.cutout(c)
            except LiveFetchError as exc:
                failures.append(_failure(sid, pid, "transport", str(exc)))
                consecutive += 1
                print(f"      {pid} {sid}: FAILED {' '.join(str(exc).split())[:160]}")
                if consecutive >= MAX_CONSECUTIVE_FAILURES:
                    aborted = True
                    print(
                        f"      {consecutive} consecutive failures: no further cutouts are "
                        "requested in this run (finished cutouts stay cached)",
                        file=sys.stderr,
                    )
                continue
            consecutive = 0
            n_new += 1
            entry = cache.put(
                name,
                data,
                {
                    "kind": "cutout",
                    "gaia_dr3_source_id": sid,
                    "url": url,
                    "fetched_at_utc": clock(),
                    "code_git_sha": git[0],
                },
            )
        else:
            data, entry = hit
        try:
            meas = measure(data, c)
        except ln.CentroidMeasurementError as exc:
            failures.append(_failure(sid, pid, exc.kind, str(exc)))
            continue
        aw = ln.separation_arcsec(ra, dec, r["ra_allwise_deg"], r["dec_allwise_deg"])
        controls.append(
            {
                "gaia_dr3_source_id": sid,
                "allwise": r["allwise"],
                "coadd_id": r["coadd_id"],
                "patch_id": pid,
                "split": "withheld",
                "l_deg": r["l_deg"],
                "b_deg": r["b_deg"],
                "gaia_ra_epoch_wise_deg": ra,
                "gaia_dec_epoch_wise_deg": dec,
                "w3_centroid_ra_deg": meas["w3_centroid_ra_deg"],
                "w3_centroid_dec_deg": meas["w3_centroid_dec_deg"],
                "offset_arcsec": meas["offset_arcsec"],
                "offset_position_angle_deg": meas["offset_position_angle_deg"],
                "sigma_stat_arcsec": float(ln.sigma_stat(r["w3snr"]).to_value(u.arcsec)),
                "allwise_catalog_offset_arcsec": aw,
                "phot_g_mean_mag": r["phot_g_mean_mag"],
                "bp_rp": r["bp_rp"],
                "parallax_mas": r["parallax_mas"],
                "pmra": r["pmra"],
                "pmdec": r["pmdec"],
                "ruwe": r["ruwe"],
                "w3snr": r["w3snr"],
                "w3mpro": r["w3mpro"],
                "w3rchi2": r["w3rchi2"],
                "w1mpro": r["w1mpro"],
                "w2mpro": r["w2mpro"],
                "nb": r["nb"],
                "na": r["na"],
                "cc_flags": r["cc_flags"],
                "ext_flg": r["ext_flg"],
                "n_gaia_neighbours": 0,
                "cutout_url": entry["url"],
                "cutout_sha256": entry["sha256"],
                "cutout_bytes": entry["bytes"],
                "cutout_fetched_at_utc": entry["fetched_at_utc"],
                "cutout_code_git_sha": entry["code_git_sha"],
            }
        )
    controls.sort(key=lambda c: (c["patch_id"], int(c["gaia_dr3_source_id"])))
    n_diverged = sum(f["kind"] == "centroid_diverged" for f in failures)
    blocking = [f for f in failures if f["kind"] in ("transport", "not_attempted")]

    print(f"[3/3] {len(controls)} measured controls; out-of-sample evaluation ...")
    evaluation = information = None
    if len(controls) >= 2:
        evaluation = ln.evaluate_large_n(
            controls,
            locked.sigma_sys,
            seed=args.seed,
            n_boot=args.n_boot,
            n_centroid_diverged=n_diverged,
        )
        inputs = {
            "gate1_withheld_n": locked.gate1_withheld[0],
            "gate1_withheld_flagged": locked.gate1_withheld[1],
            "calibration_false_positive_rates": locked.calibration_rates,
            "calibration_rates_data_tier": "illustrative_calibration",
            "predicted_n_control_stars": locked.predicted_n_control_stars,
        }
        information = {
            **ln.information_summary(
                evaluation["n_withheld"],
                evaluation["floors"]["locked_gate1"]["screen"]["3"]["n_flagged"],
                gate1_n=inputs["gate1_withheld_n"],
                gate1_flagged=inputs["gate1_withheld_flagged"],
                calibration_rates=inputs["calibration_false_positive_rates"],
                predicted_n_control_stars=inputs["predicted_n_control_stars"],
            ),
            "inputs": inputs,
        }
    complete = limit == len(patches) and not patch_failures and not blocking
    if not complete or evaluation is None:
        status = "incomplete"
    elif len(controls) < args.min_controls:
        status = "insufficient"
    else:
        status = "ok"

    patch_rows = [s["patch"] for s in done]
    keys = list(patch_rows[0]["cut_counts"]) if patch_rows else []
    stamps = [t for p in patch_rows for t in p["catalog_queried_at_utc"]]
    stamps += [c["cutout_fetched_at_utc"] for c in controls]
    queries = [q for s in done for q in s["queries"]]
    cal, unwise = locked.calibration, locked.unwise
    steps = control_cuts(args).steps()
    return {
        "kind": KIND,
        "data_tier": archive.data_tier,
        "status": status,
        "rule_version": ln.RULE_VERSION,
        "code_git_sha": git[0],
        "git_head": git[1],
        "rng_seed": args.seed,
        "query_window_utc": [min(stamps), max(stamps)] if stamps else [clock(), clock()],
        "locked_artifacts_verified": locked.artifacts,
        "locked_sigma_sys_sha256": cal.file_sha256,
        "disjoint_from_gate1_sha256": cal.file_sha256,
        "disjoint_from_unwise_sha256": unwise.file_sha256,
        "locked_inputs": {
            "sigma_sys_calibration_path": cal.path,
            "sigma_sys_calibration_sha256": cal.file_sha256,
            "sigma_sys_arcsec": float(locked.sigma_sys.to_value(u.arcsec)),
            "n_gate1_stars": len(locked.gate1_ids),
            "n_gate1_patches": len(locked.gate1_patches.patch_ids),
            "unwise_gate_path": unwise.path,
            "unwise_gate_sha256": unwise.file_sha256,
            "n_unwise_stars": len(locked.unwise_ids),
            "n_unwise_patches": len(locked.unwise_patches.patch_ids),
        },
        "measurement": MEASUREMENT,
        "sample": {
            "patches": patch_rows,
            "controls": controls,
            "selection": {
                "gaia": "parallax > 3.3333 mas (d < 300 pc), parallax_over_error > 10, BP-RP >= "
                "1.84, 10 <= G <= 16, AllWISE best neighbour (gaiadr3.allwise_best_neighbour)",
                "cuts_in_order": [
                    "exclude published Hephaistos candidates (adversary claim file)",
                    "exclude every Gate #1 and unWISE control (belt and braces: the cones do "
                    "not overlap)",
                    *[text for _, text in steps],
                ],
                "isolation_adql_template": ISOLATION_ADQL,
                "avoided_fields": [
                    {"name": n, "l": a, "b": b, "radius_deg": r} for n, a, b, r in uf.AVOID_FIELDS
                ],
                "patch_draw": f"isotropic, SeedSequence([{args.seed}, {ln.PATCH_STREAM}]), "
                f"{draws} draws",
                "candidate_order": "seeded permutation per patch, SeedSequence(["
                f"{args.seed}, {ln.ORDER_STREAM}, patch index])",
                "per_patch_cap": args.per_patch_cap,
                "split": "every control is withheld: nothing in this sample is used to fit "
                "the floor it is tested against",
                "layout_audit": audit,
                "disjointness": disjoint,
                "protocol": protocol(args),
            },
            "cut_counts_total": {k: sum(p["cut_counts"][k] for p in patch_rows) for k in keys},
        },
        "endpoints": ENDPOINTS,
        "fetch": {
            "service": ENDPOINTS["atlas_cutout"]["service"],
            "url_template": CUTOUT_URL_TEMPLATE,
            "n_selected": len(selected),
            "n_measured": len(controls),
            "n_failed": len(failures),
            "n_centroid_diverged": n_diverged,
            "n_patch_failures": len(patch_failures),
            "failures": failures,
            "n_catalog_queries": len(queries),
            "catalog_queries_sha256": canonical_sha256(queries),
            "cache_manifest_sha256": canonical_sha256(cache.manifest),
            "assembled_at_utc": clock(),
        },
        "patch_failures": patch_failures,
        "n_patches_planned": len(patches),
        "n_patches_done": len(done),
        "evaluation_config": {"n_boot": args.n_boot, "n_centroid_diverged": n_diverged},
        "evaluation": evaluation,
        "information": information,
        "config": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(args).items()},
        "caveats": CAVEATS,
    }


# ----------------------------------------------------------- artifact & promote
ARTIFACT_KEYS = (
    "data_tier",
    "rule_version",
    "code_git_sha",
    "rng_seed",
    "query_window_utc",
    "locked_sigma_sys_sha256",
    "disjoint_from_gate1_sha256",
    "disjoint_from_unwise_sha256",
    "locked_inputs",
    "measurement",
    "sample",
    "endpoints",
    "fetch",
    "evaluation_config",
    "evaluation",
    "information",
    "config",
    "caveats",
)


def artifact_doc(receipt: dict, source_receipt: dict | None) -> dict:
    """The promoted-file layout of a receipt (sealed; not yet validated)."""
    doc = {
        "id": ARTIFACT_ID,
        "schema_version": 1,
        "description": DESCRIPTION,
        **{k: receipt[k] for k in ARTIFACT_KEYS},
    }
    if source_receipt is not None:
        doc["source_receipt"] = source_receipt
    return seal_large_n(doc)


def promotion_problems(rec: dict) -> list[str]:
    """Every reason a receipt may not be promoted (cheap, receipt-level checks)."""
    problems = []
    if rec.get("kind") != KIND:
        problems.append(f"not a {KIND} receipt")
    if rec.get("data_tier") != "reproduced_archive":
        problems.append(
            f"data_tier {rec.get('data_tier')!r} is not reproduced_archive (a synthetic "
            "rehearsal payload can never be promoted)"
        )
    if rec.get("status") != "ok":
        problems.append(f"receipt status {rec.get('status')!r}")
    clean = re.compile(r"^[0-9a-f]{40}$")
    sample = rec.get("sample") or {}
    shas = {str(rec.get("code_git_sha"))}
    shas |= {str(p.get("catalog_code_git_sha")) for p in sample.get("patches", [])}
    shas |= {str(c.get("cutout_code_git_sha")) for c in sample.get("controls", [])}
    dirty = sorted(s for s in shas if not clean.match(s))
    if dirty:
        problems.append(f"not built from a clean commit (git sha {dirty})")
    n = len(sample.get("controls", []))
    if n < WISE_LARGE_N_MIN_WITHHELD:
        problems.append(
            f"undersized sample: n_withheld = {n}, at least {WISE_LARGE_N_MIN_WITHHELD} required"
        )
    if len(sample.get("patches", [])) < WISE_LARGE_N_MIN_PATCHES:
        problems.append(f"fewer than {WISE_LARGE_N_MIN_PATCHES} patches")
    if rec.get("patch_failures"):
        problems.append(f"{len(rec['patch_failures'])} patch failure(s)")
    if (rec.get("locked_artifacts_verified") or {}) != LOCKED_ARTIFACTS:
        problems.append("receipt was not built against the five locked artifacts")
    return problems


def promotion_check(
    rec: dict, locked: Locked, source_receipt: dict | None
) -> tuple[list[str], dict | None, bytes | None]:
    """Receipt-level checks, then the full artifact validation: (problems, doc, bytes)."""
    problems = promotion_problems(rec)
    if problems:
        return problems, None, None
    try:
        doc = artifact_doc(rec, source_receipt)
        out_bytes = large_n_bytes(doc)
        if len(out_bytes) >= WISE_LARGE_N_MAX_BYTES:
            return (
                [f"oversized output: {len(out_bytes)} bytes is not < {WISE_LARGE_N_MAX_BYTES}"],
                None,
                None,
            )
        # Validate what will actually be on disk: the serialised bytes, re-read.
        on_disk = json.loads(out_bytes)
        model = WiseLargeNFalseAlarmFile.model_validate(on_disk)
        verify_large_n(on_disk, model, locked.calibration, locked.unwise)
    except (FermiDeskError, KeyError, ValueError) as exc:
        kind = "leakage violation: " if isinstance(exc, LeakageError) else ""
        return [f"{kind}{type(exc).__name__}: {exc}"], None, None
    return [], doc, out_bytes


def promote(receipt_path: Path, out_file: Path = OUT_FILE, root: Path = ROOT) -> int:
    raw = receipt_path.read_bytes()
    rec = json.loads(raw)
    try:
        rel = receipt_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel = receipt_path.name
    problems = promotion_problems(rec)
    doc = out_bytes = None
    if not problems:
        try:
            locked = load_locked(root)
        except FermiDeskError as exc:
            problems = [f"{type(exc).__name__}: {exc}"]
        else:
            problems, doc, out_bytes = promotion_check(
                rec, locked, {"path": rel, "sha256": hashlib.sha256(raw).hexdigest()}
            )
    if problems or doc is None or out_bytes is None:
        print("Refusing to promote: " + "; ".join(problems), file=sys.stderr)
        return 1
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_bytes(out_bytes)
    sha = hashlib.sha256(out_bytes).hexdigest()
    print(f"Promoted -> {out_file.as_posix()} ({len(out_bytes)} bytes, < 5 MB)")
    print(f"  file sha256    {sha}")
    print(f"  content_sha256 {doc['content_sha256']}")
    print(f"SHA-256 pin for data/surveys/{IR_SURVEY}.yaml (inside the `infrared:` block):")
    print(f'  large_n_control_path: "{WISE_LARGE_N_PATH}"')
    print(f'  large_n_control_sha256: "{sha}"')
    return 0


# ---------------------------------------------------------------------- report
def _fmt_rate(r: dict) -> str:
    lo, hi = r["clopper_pearson_95"]
    return f"{r['n_flagged']}/{r['n_stars']} = {r['rate']:.4f} (95% CP {lo:.4f}-{hi:.4f})"


def report(evaluation: dict, information: dict, indent: str = "      ") -> None:
    for name, f in evaluation["floors"].items():
        q = f["normalized_offset_quantiles"]
        print(f'{indent}[{name}] sigma_sys = {f["sigma_sys_arcsec"]:.4f}"  {f["role"]}')
        print(
            f"{indent}  "
            + "; ".join(f"{k}-sigma {_fmt_rate(f['screen'][str(k)])}" for k in ln.SIGMA_LEVELS)
        )
        print(
            f"{indent}  Rayleigh KS p = {f['ks_rayleigh_p_value']:.4g}; r/sigma_tot p95 "
            f"{q['p95']:.3f}, p99 {q['p99']:.3f}, p99.5 {q['p99p5']:.3f}, max {q['max']:.3f}"
        )
    fresh = evaluation["fresh_sigma_sys"]
    est = ", ".join(f'{k} {v:.4f}"' for k, v in fresh["by_estimator_arcsec"].items())
    print(f"{indent}fresh-sample sigma_sys (DIAGNOSTIC ONLY, never replaces the lock): {est}")
    print(
        f"{indent}{len(evaluation['outliers_above_3sigma_locked_floor'])} star(s) above 3 sigma "
        f"at the locked floor; {evaluation['centroid_diverged']['n_stars']} diverged centroid(s)"
    )
    upd = information["screen_false_alarm_update"]
    print(
        f"{indent}BOED: predicted {information['predicted']['eig_bits']:.3f} bits at n = "
        f"{information['predicted']['n_control_stars']:,}; same definition at the realized n: "
        f"{information['same_definition_at_realized_n']['eig_bits']:.4f} bits; realized update "
        f"of the screen false-alarm rate: {upd['realized_information_bits']:.3f} bits "
        f"(posterior 95% upper bound {upd['posterior']['upper_95']:.4f})"
    )


def write_receipt(receipt: dict, out_dir: Path, seed: int) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = out_dir / f"{KIND}-seed{seed}-{stamp}.json"
    out.write_text(json.dumps(receipt) + "\n", encoding="utf-8")
    return out


# --------------------------------------------------------------------- dry run
def rehearse(
    args: argparse.Namespace,
    locked: Locked | None = None,
    *,
    n_patches: int | None = None,
    per_patch: int | None = None,
) -> dict:
    """The whole pipeline on SYNTHETIC cutouts, in memory (``synthetic_proxy``)."""
    locked = locked if locked is not None else load_locked()
    per = int(args.rehearsal_per_patch if per_patch is None else per_patch)
    sized = argparse.Namespace(
        **{
            **vars(args),
            "n_patches": int(args.n_patches if n_patches is None else n_patches),
            "per_patch_cap": per,
            "max_patches": None,
            "max_new_cutouts": None,
        }
    )
    archive = SyntheticArchive(args.seed, per, locked.sigma_sys)
    return run_campaign(archive, Cache(None), locked, sized, git_state(ROOT))


def _as_archive(receipt: dict) -> dict:
    """A rehearsal receipt relabelled as a clean archive run (refusal tests only)."""
    rec = copy.deepcopy(receipt)
    clean = "0" * 40
    rec["data_tier"], rec["code_git_sha"] = "reproduced_archive", clean
    for p in rec["sample"]["patches"]:
        p["catalog_code_git_sha"] = clean
    for c in rec["sample"]["controls"]:
        c["cutout_code_git_sha"] = clean
    return rec


def refusal_cases(receipt: dict, locked: Locked) -> list[tuple[str, str, bool]]:
    """``--promote-from`` refusals, provoked on purpose: (case, first problem, refused as meant)."""
    src = {"path": "rehearsal", "sha256": "0" * 64}
    clean = _as_archive(receipt)
    dirty = copy.deepcopy(clean)
    dirty["code_git_sha"] = "dirty"
    small = copy.deepcopy(clean)
    small["sample"]["controls"] = small["sample"]["controls"][: WISE_LARGE_N_MIN_WITHHELD - 1]
    out = []
    for name, rec, needle in (
        ("a synthetic payload", receipt, "synthetic"),
        ("a dirty git_sha", dirty, "clean commit"),
        ("an undersized sample (n_withheld < 1000)", small, "undersized"),
    ):
        problems = promotion_problems(rec)
        out.append((name, problems[0] if problems else "", any(needle in p for p in problems)))
    for name, donor in (
        ("a Gate #1 star in the sample", locked.gate1_ids[0]),
        ("an unWISE star in the sample", locked.unwise_ids[0]),
    ):
        leaked = copy.deepcopy(clean)
        leaked["sample"]["controls"][0]["gaia_dr3_source_id"] = donor
        problems, _, _ = promotion_check(leaked, locked, src)
        out.append((name, problems[0] if problems else "", any("leakage" in p for p in problems)))
    return out


def leakage_guards(receipt: dict, locked: Locked) -> list[tuple[str, bool]]:
    """Every zero-leakage guard, provoked on purpose: each must raise ``LeakageError``."""
    fresh = [c["gaia_dr3_source_id"] for c in receipt["sample"]["controls"]]

    def on_prior(prior: ln.PriorPatches) -> list[dict]:
        gal = prior.centres.galactic
        return [
            {
                "patch_id": "X01",
                "l_deg": float(gal.l.deg[0]),
                "b_deg": float(gal.b.deg[0]),
                "radius_deg": 2.0,
            }
        ]

    refit = copy.deepcopy(artifact_doc(receipt, None))
    refit["evaluation"]["floors"]["locked_gate1"]["sigma_sys_arcsec"] = receipt["evaluation"][
        "floors"
    ]["fresh_robust_median"]["sigma_sys_arcsec"]
    cases = {
        "a locked Gate #1 star in the large-N sample": lambda: (
            ln.assert_disjoint_from_prior_samples(
                [*fresh, locked.gate1_ids[0]], locked.gate1_ids, locked.unwise_ids
            )
        ),
        "a locked unWISE star in the large-N sample": lambda: ln.assert_disjoint_from_prior_samples(
            [*fresh, locked.unwise_ids[0]], locked.gate1_ids, locked.unwise_ids
        ),
        "a patch on a locked Gate #1 patch": lambda: ln.patch_layout_audit(
            on_prior(locked.gate1_patches),
            locked.gate1_patches,
            locked.unwise_patches,
            min_abs_b=0.0 * u.deg,
        ),
        "a patch on a locked unWISE patch": lambda: ln.patch_layout_audit(
            on_prior(locked.unwise_patches),
            locked.gate1_patches,
            locked.unwise_patches,
            min_abs_b=0.0 * u.deg,
        ),
        "an artifact evaluated at a refitted floor": lambda: (
            WiseLargeNFalseAlarmFile.model_validate(seal_large_n(refit))
        ),
    }
    out = []
    for name, call in cases.items():
        try:
            call()
        except LeakageError:
            out.append((name, True))
        else:
            out.append((name, False))
    return out


def dry_run(args: argparse.Namespace) -> int:
    locked = load_locked()
    print("[1/6] Locked artifacts (SHA-256 verified, read-only):")
    for rel, sha in locked.artifacts.items():
        print(f"      {rel}  {sha}")
    print(
        f"      Gate #1: {len(locked.gate1_ids)} stars in {len(locked.gate1_patches.patch_ids)} "
        f'patches, locked sigma_sys = {locked.sigma_sys.to_value(u.arcsec):.4f}" (withheld '
        f"{locked.gate1_withheld[1]}/{locked.gate1_withheld[0]} 3-sigma false alarms); unWISE: "
        f"{len(locked.unwise_ids)} stars in {len(locked.unwise_patches.patch_ids)} patches"
    )

    patches, draws, audit = draw_patches(args, locked)
    print(
        f"[2/6] {len(patches)} patches (seed {args.seed}, {draws} draws; whole cone at |b| > "
        f"{args.min_abs_b:g} deg, LMC/SMC/M31 avoided, >= {args.min_patch_separation_deg:g} deg "
        f"apart, >= {args.min_prior_separation_deg:g} deg from every Gate #1 / unWISE patch):"
    )
    for p in patches:
        print(
            f"      {p['patch_id']}: l={p['l_deg']:7.2f} b={p['b_deg']:+7.2f} deg  nearest "
            f"Gate #1 {p['nearest_gate1_patch_id']} at "
            f"{p['nearest_gate1_patch_separation_deg']:6.2f} deg, unWISE "
            f"{p['nearest_unwise_patch_id']} at {p['nearest_unwise_patch_separation_deg']:6.2f} deg"
        )
    print(
        f"      layout audit: min cone |b| {audit['min_cone_abs_b_deg']:.2f} deg; min patch "
        f"separation {audit['min_patch_separation_deg']:.2f} deg; nearest Gate #1 patch "
        f"{audit['min_gate1_separation_deg']:.2f} deg; nearest unWISE patch "
        f"{audit['min_unwise_separation_deg']:.2f} deg (cones of radius "
        f"{args.patch_radius_deg:g} deg cannot overlap a locked cone)"
    )
    print(
        f"      plan: at most {args.per_patch_cap} controls per patch -> at most "
        f"{args.per_patch_cap * len(patches)} controls; promotion needs >= "
        f"{WISE_LARGE_N_MIN_WITHHELD} measured"
    )

    g_adql, a_adql = patch_adql(patches[0], args)
    print(
        f"[3/6] Queries a live --fetch would send (NOT sent now). Patch {patches[0]['patch_id']}:"
    )
    print(f"      Gaia    [{ARI_TAP}]\n        {g_adql}")
    print(f"      AllWISE [{IRSA_TAP}]\n        {a_adql}")
    print(f"      Isolation, per candidate [{ARI_TAP}]\n        {ISOLATION_ADQL}")
    print(f"      Atlas W3 cutout, per selected star:\n        {CUTOUT_URL_TEMPLATE}")
    print(f"        tile choice  {ENDPOINTS['atlas_cutout']['tile_choice']}")
    print(f"        evidence     {ENDPOINTS['atlas_cutout']['verified_note']}")

    print(f"[4/6] Cache {args.cache_dir.as_posix()} (gitignored): {cache_report(args.cache_dir)}")

    print(
        f"[5/6] SYNTHETIC rehearsal (synthetic_proxy, in memory): {args.rehearsal_per_patch} "
        f"stars per patch, registration error drawn at the locked floor, "
        f"{REHEARSAL_N_OUTLIERS} stars displaced by "
        f'{REHEARSAL_OUTLIER_SHIFT.to_value(u.arcsec):g}"'
    )
    receipt = rehearse(args, locked)
    if receipt["status"] != "ok":
        print("DRY RUN FAILED: the synthetic rehearsal did not complete", file=sys.stderr)
        return 1
    report(receipt["evaluation"], receipt["information"])
    guards = leakage_guards(receipt, locked)
    for name, ok in guards:
        print(f"      LeakageError guard - {name}: {'raised' if ok else 'NOT RAISED'}")

    doc = artifact_doc(receipt, None)
    model = WiseLargeNFalseAlarmFile.model_validate(doc)
    size = len(large_n_bytes(doc))
    detail = verify_large_n(doc, model, locked.calibration, locked.unwise)
    print(
        f"[6/6] Schema WiseLargeNFalseAlarmFile valid ({model.data_tier}), {size} bytes "
        f"(< 5 MB); offline recomputation: {detail}"
    )
    refusals = refusal_cases(receipt, locked)
    for name, problem, ok in refusals:
        print(
            f"      --promote-from refuses {name}: "
            f"{problem[:150] if ok else 'NOT REFUSED AS EXPECTED: ' + problem[:120]}"
        )
    outliers = receipt["evaluation"]["outliers_above_3sigma_locked_floor"]
    ok = (
        all(flag for _, flag in guards)
        and all(flag for *_, flag in refusals)
        and size < WISE_LARGE_N_MAX_BYTES
        and len(outliers) >= REHEARSAL_N_OUTLIERS
        and model.n_withheld >= WISE_LARGE_N_MIN_WITHHELD
        and all(c["split"] == "withheld" for c in receipt["sample"]["controls"])
    )
    if not ok:
        print("DRY RUN FAILED: rehearsal invariants violated", file=sys.stderr)
        return 1
    print("DRY RUN OK: zero outbound network requests, no files written.")
    return 0


# ------------------------------------------------------------------ live fetch
def live_fetch(args: argparse.Namespace) -> int:
    global _NETWORK_ALLOWED
    git = git_state(ROOT)
    if git[0] in ("dirty", "unknown") and not args.allow_dirty:
        print(
            f"Refusing a live fetch from a {git[0]} git tree: every archive experiment needs a "
            "clean committed code_git_sha before querying external servers (V0_2_ROADMAP "
            "guardrail 3). Commit first, or pass --allow-dirty for a smoke test whose receipt "
            "can never be promoted.",
            file=sys.stderr,
        )
        return 2
    locked = load_locked()
    print(
        f"[0/3] Locked artifacts verified; cache {args.cache_dir.as_posix()}: "
        f"{cache_report(args.cache_dir)}"
    )
    cache = Cache(args.cache_dir)
    _NETWORK_ALLOWED = True
    try:
        receipt = run_campaign(LiveArchive(args.sleep, Clock()), cache, locked, args, git)
    finally:
        _NETWORK_ALLOWED = False
    if receipt["evaluation"] is not None:
        report(receipt["evaluation"], receipt["information"])
    fetch = receipt["fetch"]
    print(
        f"      patches {receipt['n_patches_done']}/{receipt['n_patches_planned']} "
        f"({fetch['n_patch_failures']} failed); controls selected {fetch['n_selected']}, "
        f"measured {fetch['n_measured']}, failed {fetch['n_failed']} "
        f"({fetch['n_centroid_diverged']} diverged centroid)"
    )
    out = write_receipt(receipt, args.out, args.seed)
    print(f"Receipt ({receipt['status']}): {out.as_posix()}")
    return 0 if receipt["status"] == "ok" else 1


# ------------------------------------------------------------------------ main
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="offline rehearsal, no network")
    mode.add_argument("--fetch", action="store_true", help="LIVE archive queries (opt-in)")
    mode.add_argument("--promote-from", type=Path, default=None, metavar="RECEIPT")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--n-patches", type=int, default=DEFAULT_N_PATCHES)
    ap.add_argument(
        "--per-patch-cap",
        type=int,
        default=DEFAULT_PER_PATCH_CAP,
        help="most controls taken from one patch, in its seeded candidate order",
    )
    ap.add_argument(
        "--min-controls",
        type=int,
        default=WISE_LARGE_N_MIN_WITHHELD,
        help="measured controls needed for receipt status 'ok'",
    )
    ap.add_argument("--patch-radius-deg", type=float, default=2.0)
    ap.add_argument("--min-abs-b", type=float, default=30.0)
    ap.add_argument("--min-prior-separation-deg", type=float, default=6.0)
    ap.add_argument("--min-patch-separation-deg", type=float, default=12.0)
    ap.add_argument("--w3-snr-min", type=float, default=8.0)
    ap.add_argument("--w3-snr-max", type=float, default=20.0)
    ap.add_argument("--ruwe-max", type=float, default=1.4)
    ap.add_argument("--isolation-arcsec", type=float, default=15.0)
    ap.add_argument("--n-boot", type=int, default=1000, help="bootstrap draws (diagnostic floor)")
    ap.add_argument("--rehearsal-per-patch", type=int, default=18, help="dry-run stars per patch")
    ap.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    ap.add_argument("--out", type=Path, default=OUT_DIR, help="receipt directory")
    ap.add_argument("--out-file", type=Path, default=OUT_FILE, help="promoted artifact path")
    ap.add_argument(
        "--max-patches", type=int, default=None, help="smoke test: only the first K patches"
    )
    ap.add_argument(
        "--max-new-cutouts", type=int, default=None, help="cap cutouts fetched in this run"
    )
    ap.add_argument("--sleep", type=float, default=0.25, help="pause between live requests [s]")
    ap.add_argument("--allow-dirty", action="store_true", help="smoke test; never promotable")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.promote_from is not None:
        return promote(args.promote_from, args.out_file)
    if args.dry_run:
        return dry_run(args)
    return live_fetch(args)


if __name__ == "__main__":
    raise SystemExit(main())
