"""Opt-in cadence injection-recovery audit runner for ``bl692_fixed_power_recovery_audit``.

``v0.4.0b-prep2`` (Windows-safe, pure-NumPy subband kernel + HTTP-Range live runner):

Offline modes (100% offline, zero network calls):

* ``--dry-run``: builds a deterministic ``synthetic_proxy`` ``FixedPowerRecoveryFile``
  covering all 692 locked Breakthrough Listen primaries (stratified by Galactic-latitude HI
  noise tier and EIRP-ratio bin, with exact 95% Clopper-Pearson intervals, zero-injection
  decoys, and a post-freeze synthetic drand manifest digest), writes it to ``--out`` (or a
  temporary directory), and verifies it end-to-end through
  ``registry.load_fixed_power_recovery_file``.
* ``--verify-artifact <path>``: runs full offline schema, digest, Clopper-Pearson, and
  decoy re-verification on any candidate recovery JSON.
* ``--promote-from <candidate>``: refuses promotion unless the candidate carries
  ``data_tier == 'reproduced_archive'``, a clean 40-hex ``code_git_sha``, size strictly
  below 5 MB, matching ``content_sha256``, strict blinding
  (``frozen_at_utc < earliest_injection_utc``), ``n_observed >= 600``, and full offline
  re-derivation.
* ``--freeze-state --work-dir <dir>``: verifies clean 40-hex ``code_git_sha``, hashes the
  frozen mission spec + locked catalog + pointing overlay + pipeline rules, and writes an
  immutable ``frozen_state.json`` (``frozen_state_sha256``, ``frozen_at_utc``).

Live archival modes (opt-in; require ``--extra radio-audit``: ``h5py``, ``hdf5plugin``,
``httpx``):

* ``--census-hi --work-dir <dir> [--workers 4]``: queries the Breakthrough Listen Open Data
  API (``limit=500``, local filter for HDF5, ``1050 <= center_freq <= 1950`` MHz,
  ``57380 <= mjd <= 57825``), slices the single coarse channel containing ``f_topo(MJD)``
  from ``0002.h5`` via HTTP Range requests, measures ``R_HI(f_topo)``, assigns
  ``target_stratum`` (``quiet_off_plane`` / ``moderate_hi`` / ``bright_hi_plane`` /
  ``unobserved``), logs ``src_raj``/``src_dej`` for the 14 Isaacson ``-10 deg`` + 3
  ``-00 deg`` audit stars, and checkpoints ``census_hi.json`` atomically.
* ``--run-live --work-dir <dir> --drand-round <R> --out <candidate.json> [--workers 4]``:
  fetches and BLS-verifies drand quicknet round ``R``, verifies
  ``frozen_at_utc < drand_time < earliest_injection_utc``, deterministically draws 180
  stratified cadences (60 per HI tier) + 90 zero-injection decoys from drand randomness,
  streams single coarse-channel ``0000.h5`` slices over HTTP Range (discarding raw arrays
  immediately so peak disk stays < 2 GB), checkpoints per-cadence outcomes atomically to
  ``--work-dir``, and seals the ``< 5 MB`` ``reproduced_archive`` candidate JSON.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import astropy.units as u
import numpy as np
import yaml
from astropy.coordinates import EarthLocation, SkyCoord, solar_system_ephemeris
from astropy.time import Time

from fermi_desk.errors import LeakageError, ProvenanceError, WitnessVerificationError
from fermi_desk.inference.engine import git_state
from fermi_desk.intake.drand import (
    QUICKNET_PROFILE,
    DrandPulse,
    round_time_unix_s,
    verify_quicknet_pulse,
)
from fermi_desk.models import hephaistos
from fermi_desk.registry import (
    find_project_root,
    fixed_power_recovery_bytes,
    load_factor_graph,
    load_fixed_power_recovery_file,
    load_targets,
    seal_fixed_power_recovery,
    sha256_file,
)
from fermi_desk.schemas import (
    DEFAULT_HI_NOISE_TIER_THRESHOLDS,
    FIXED_POWER_RECOVERY_PATH,
    FIXED_POWER_UNOBSERVED_STRATUM,
)

SURVEY_ID = "bl_enriquez_2017_692"
MISSION_SPEC_REL_PATH = "data/missions/bl692_fixed_power_recovery_audit/spec.json"
POINTING_OVERLAY_REL_PATH = "data/adversary_claims/isaacson_2017_dec_sign_flip.yaml"
HI_REST_FREQUENCY_MHZ = 1420.405752
C_M_S = 299_792_458.0
# Green Bank Telescope (GBT) geodetic coordinates (WGS84, NRAO/GBO).
GBT_LOCATION = EarthLocation.from_geodetic(
    lon=-79.839835 * u.deg,
    lat=38.433121 * u.deg,
    height=807.43 * u.m,
)
DEFAULT_EIRP_RATIO_BINS: tuple[tuple[float, float], ...] = (
    (0.0, 1.0),
    (1.0, 1.6),
    (1.6, 3.2),
    (3.2, 10.0),
    (10.0, 1.0e12),
)
# Representative injection EIRP / EIRP_min ratio inside each stratum bin.
DEFAULT_EIRP_RATIO_INJECT_VALUES: tuple[float, ...] = (0.7, 1.3, 2.2, 5.5, 15.0)
HI_NOISE_TIERS: tuple[str, ...] = ("quiet_off_plane", "moderate_hi", "bright_hi_plane")
CADENCE_PATTERNS: tuple[str, ...] = ("ABACAD", "ABABAB")

# Enriquez et al. (2017) Sec. III.B pipeline & search constants.
VEGAS_FINE_CHANNEL_HZ = 2.8355
VEGAS_COARSE_WIDTH_MHZ = 2.9296875
DEFAULT_ON_SNR_THRESHOLD = 25.0
DEFAULT_OFF_SNR_THRESHOLD = 20.0
DEFAULT_OFF_VETO_WINDOW_HZ = 600.0
DEFAULT_ZERO_DRIFT_VETO_HZ_S = 0.01
DEFAULT_DRIFT_RANGE_HZ_S: tuple[float, float] = (-2.0, 2.0)
N_DRIFT_STEPS = 401
DRIFT_GRID_HZ_S = np.linspace(
    DEFAULT_DRIFT_RANGE_HZ_S[0], DEFAULT_DRIFT_RANGE_HZ_S[1], N_DRIFT_STEPS
)
DEFAULT_SEARCH_HALF_WINDOW_MHZ = 0.5
RECOVERY_FREQ_TOL_HZ = 15.0
RECOVERY_DRIFT_TOL_HZ_S = 0.03
GBT_LBAND_NOTCH_MHZ: tuple[float, float] = (1200.0, 1341.0)
DEFAULT_EDGE_MASK_FRACTION = 0.05

# Live archive query & safety defaults.
BL_OPENDATA_QUERY_URL = "https://seti.berkeley.edu/opendata/api/query-files"
BL_API_LIMIT = 500
BL_FREQ_FILTER_MHZ: tuple[float, float] = (1050.0, 1950.0)
BL_MJD_FILTER_RANGE: tuple[float, float] = (57380.0, 57825.0)
DRAND_ENDPOINTS: tuple[str, ...] = (
    f"https://api.drand.sh/{QUICKNET_PROFILE.chain_hash}/public",
    f"https://drand.cloudflare.com/{QUICKNET_PROFILE.chain_hash}/public",
    f"https://api2.drand.sh/{QUICKNET_PROFILE.chain_hash}/public",
)
HTTP_RANGE_BLOCK_BYTES = 64 * 1024  # 64 KiB metadata cache block
HTTP_RANGE_MAX_BYTES_PER_FILE = 150 * 1024 * 1024  # 150 MB hard per-file safety cap
CADENCES_PER_HI_TIER = 60
N_ZERO_INJECTION_DECOYS = 90
DEFAULT_WORK_DIR = Path.home() / ".fermi-desk" / "bl692_audit"


# ================================================================== atomic I/O
def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write bytes to ``path`` (Windows- and POSIX-safe)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write canonical UTF-8 JSON to ``path``."""
    raw = (json.dumps(payload, indent=1, sort_keys=True) + "\n").encode("utf-8")
    atomic_write_bytes(path, raw)


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


# =================================================== topocentric HI & overlay
def load_pointing_overlay_tables(
    root: Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], str]:
    """Load the pinned Isaacson ``-10 deg`` overlay and ``-00 deg`` secondary discrepancy rows.

    Returns ``(corrections_by_name, minus_zero_by_name, overlay_sha256)``.
    Applied strictly in memory; ``data/catalogs/bl_692_targets.csv`` is never mutated.
    """
    overlay_path = root / POINTING_OVERLAY_REL_PATH
    overlay_sha = sha256_file(overlay_path)
    doc = yaml.safe_load(overlay_path.read_text(encoding="utf-8"))
    corrections: dict[str, dict[str, Any]] = {}
    for row in doc.get("pointing_corrections", []):
        corrections[str(row["target_name"])] = dict(row)
    minus_zero: dict[str, dict[str, Any]] = {}
    for disc in doc.get("secondary_discrepancies", []):
        for row in disc.get("records", []):
            minus_zero[str(row["target_name"])] = dict(row)
    return corrections, minus_zero, overlay_sha


def gbt_topocentric_hi_shift(
    ra_deg: float,
    dec_deg: float,
    mjd: float,
    rest_freq_mhz: float = HI_REST_FREQUENCY_MHZ,
    intrinsic_drift_hz_s: float = 0.0,
    *,
    dt_s: float = 300.0,
    drift_range_hz_s: tuple[float, float] = DEFAULT_DRIFT_RANGE_HZ_S,
    zero_drift_veto_hz_s: float = DEFAULT_ZERO_DRIFT_VETO_HZ_S,
) -> dict[str, Any]:
    """Compute offline GBT topocentric frequency & drift rate for an SSB narrowband beacon.

    Uses Astropy's built-in ephemeris with ``delta_ut1_utc = 0.0`` so no IERS network
    download is ever triggered (100% offline safe under ``tests/conftest.py``).
    """
    if not (math.isfinite(ra_deg) and math.isfinite(dec_deg) and math.isfinite(mjd)):
        raise ValueError("ra_deg, dec_deg, and mjd must be finite")
    if not (math.isfinite(rest_freq_mhz) and rest_freq_mhz > 0.0):
        raise ValueError("rest_freq_mhz must be finite and positive")
    if not (math.isfinite(dt_s) and dt_s > 0.0):
        raise ValueError("dt_s must be finite and positive")

    coord = SkyCoord(ra=ra_deg * u.deg, dec=dec_deg * u.deg, frame="icrs")
    t0 = Time(mjd, format="mjd", scale="utc")
    t1 = Time(mjd + dt_s / 86400.0, format="mjd", scale="utc")
    # Pin UT1-UTC = 0.0 to avoid any IERS table download while keeping < 1e-4 Hz/s accuracy.
    t0.delta_ut1_utc = 0.0
    t1.delta_ut1_utc = 0.0
    with solar_system_ephemeris.set("builtin"):
        v0 = coord.radial_velocity_correction(
            kind="barycentric", obstime=t0, location=GBT_LOCATION
        ).to_value(u.m / u.s)
        v1 = coord.radial_velocity_correction(
            kind="barycentric", obstime=t1, location=GBT_LOCATION
        ).to_value(u.m / u.s)

    rest_hz = rest_freq_mhz * 1.0e6
    f0_hz = rest_hz * (1.0 + v0 / C_M_S)
    f1_hz = rest_hz * (1.0 + v1 / C_M_S)
    bary_accel_drift = (f1_hz - f0_hz) / dt_s
    total_drift = bary_accel_drift + float(intrinsic_drift_hz_s)
    d_lo, d_hi = drift_range_hz_s
    return {
        "ra_deg": float(ra_deg),
        "dec_deg": float(dec_deg),
        "mjd": float(mjd),
        "rest_frequency_mhz": float(rest_freq_mhz),
        "barycentric_velocity_m_s": float(v0),
        "topocentric_frequency_mhz": float(f0_hz / 1.0e6),
        "frequency_shift_khz": float((f0_hz - rest_hz) / 1.0e3),
        "topocentric_drift_hz_s": float(total_drift),
        "within_drift_range": bool(d_lo <= total_drift <= d_hi),
        "clears_zero_drift_veto": bool(abs(total_drift) >= zero_drift_veto_hz_s),
        "drift_range_hz_s": [float(d_lo), float(d_hi)],
        "zero_drift_veto_hz_s": float(zero_drift_veto_hz_s),
    }


def classify_hi_noise_tier(
    r_hi: float | None,
    thresholds: Mapping[str, float] = DEFAULT_HI_NOISE_TIER_THRESHOLDS,
) -> str:
    """Assign HI noise tier from dimensionless ``R_HI`` using pre-registered cutpoints.

    - ``r_hi is None`` or non-finite / non-positive -> ``"unobserved"``
    - ``r_hi < quiet_off_plane_max`` (1.25) -> ``"quiet_off_plane"``
    - ``1.25 <= r_hi < moderate_hi_max`` (2.25) -> ``"moderate_hi"``
    - ``r_hi >= 2.25`` -> ``"bright_hi_plane"``
    """
    if r_hi is None or not math.isfinite(r_hi) or r_hi <= 0.0:
        return FIXED_POWER_UNOBSERVED_STRATUM
    if r_hi < float(thresholds["quiet_off_plane_max"]):
        return "quiet_off_plane"
    if r_hi < float(thresholds["moderate_hi_max"]):
        return "moderate_hi"
    return "bright_hi_plane"


def assign_hi_noise_tiers(ra_deg: np.ndarray, dec_deg: np.ndarray) -> list[str]:
    """Deterministic Galactic-latitude HI-noise tier assignment for offline rehearsal."""
    coords = SkyCoord(ra=ra_deg * u.deg, dec=dec_deg * u.deg, frame="icrs")
    abs_b = np.abs(coords.galactic.b.to_value(u.deg))
    tiers: list[str] = []
    for b in abs_b:
        if b < 10.0:
            tiers.append("bright_hi_plane")
        elif b < 30.0:
            tiers.append("moderate_hi")
        else:
            tiers.append("quiet_off_plane")
    return tiers


# ============================================ HTTP-Range HDF5 Subband Reader
class KeepAliveHTTPRangeFile(io.RawIOBase):
    """Seekable ``io.RawIOBase`` over HTTP Range requests for remote HDF5 slicing.

    Features:
    - ``httpx.Client(http2=False)`` keep-alive connection reuse.
    - 64 KiB aligned metadata block LRU cache so HDF5 superblock / B-tree / chunk-index
      seeks avoid redundant network round-trips.
    - Exponential backoff retries on transient HTTP 429 / 5xx and transport/connection resets.
    - Hard per-file byte cap (default 150 MB) preventing runaway downloads.
    """

    def __init__(
        self,
        url: str,
        *,
        client: Any | None = None,
        block_size: int = HTTP_RANGE_BLOCK_BYTES,
        max_cache_blocks: int = 128,
        max_bytes: int = HTTP_RANGE_MAX_BYTES_PER_FILE,
        max_retries: int = 5,
        backoff_base_s: float = 0.5,
        timeout_s: float = 60.0,
    ) -> None:
        super().__init__()
        if block_size <= 0:
            raise ValueError("block_size must be positive")
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        self.url = url
        self.block_size = int(block_size)
        self.max_cache_blocks = int(max_cache_blocks)
        self.max_bytes = int(max_bytes)
        self.max_retries = int(max_retries)
        self.backoff_base_s = float(backoff_base_s)
        self._pos = 0
        self._cache: OrderedDict[int, bytes] = OrderedDict()
        self.bytes_fetched = 0
        self.http_requests = 0

        if client is not None:
            self._client = client
            self._owns_client = False
        else:
            import httpx

            self._client = httpx.Client(
                http2=False,
                follow_redirects=True,
                timeout=timeout_s,
                headers={"User-Agent": "fermi-desk-bl692-recovery-audit/0.4.0b"},
            )
            self._owns_client = True

        self._size = self._probe_size()

    def _request_with_retry(self, method: str, headers: dict[str, str] | None = None) -> Any:
        import httpx

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                self.http_requests += 1
                resp = self._client.request(method, self.url, headers=headers)
                if resp.status_code in (429, 500, 502, 503, 504):
                    if attempt < self.max_retries:
                        retry_after = resp.headers.get("Retry-After")
                        delay = (
                            float(retry_after)
                            if retry_after and retry_after.replace(".", "", 1).isdigit()
                            else self.backoff_base_s * (2.0**attempt)
                        )
                        time.sleep(min(delay, 30.0))
                        continue
                    resp.raise_for_status()
                resp.raise_for_status()
                return resp
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(min(self.backoff_base_s * (2.0**attempt), 30.0))
                    continue
                raise OSError(
                    f"HTTP range request failed after {self.max_retries + 1} attempts for "
                    f"{self.url}: {exc}"
                ) from exc
        raise OSError(f"HTTP request failed for {self.url}: {last_exc}")

    def _probe_size(self) -> int:
        try:
            resp = self._request_with_retry("HEAD")
            cl = resp.headers.get("Content-Length")
            if cl is not None and cl.isdigit():
                return int(cl)
        except Exception:
            pass
        resp = self._request_with_retry("GET", headers={"Range": "bytes=0-0"})
        self._charge_bytes(len(resp.content))
        cr = resp.headers.get("Content-Range", "")
        if "/" in cr:
            total_str = cr.rsplit("/", 1)[1].strip()
            if total_str.isdigit():
                return int(total_str)
        cl = resp.headers.get("Content-Length")
        if cl is not None and cl.isdigit():
            return int(cl)
        raise OSError(f"Unable to determine remote file size for {self.url}")

    def _charge_bytes(self, n: int) -> None:
        if self.bytes_fetched + n > self.max_bytes:
            raise OSError(
                f"Per-file byte safety cap exceeded for {self.url}: "
                f"{self.bytes_fetched + n} > {self.max_bytes} bytes"
            )
        self.bytes_fetched += n

    def _fetch_range(self, start: int, end_inclusive: int) -> bytes:
        n_want = end_inclusive - start + 1
        if n_want <= 0:
            return b""
        if self.bytes_fetched + n_want > self.max_bytes:
            raise OSError(
                f"Per-file byte safety cap would be exceeded for {self.url}: "
                f"{self.bytes_fetched + n_want} > {self.max_bytes} bytes"
            )
        resp = self._request_with_retry("GET", headers={"Range": f"bytes={start}-{end_inclusive}"})
        data = resp.content
        self._charge_bytes(len(data))
        return data

    def _get_block(self, block_idx: int) -> bytes:
        if block_idx in self._cache:
            self._cache.move_to_end(block_idx)
            return self._cache[block_idx]
        start = block_idx * self.block_size
        end = min(self._size - 1, start + self.block_size - 1)
        data = self._fetch_range(start, end)
        self._cache[block_idx] = data
        if len(self._cache) > self.max_cache_blocks:
            self._cache.popitem(last=False)
        return data

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            new_pos = offset
        elif whence == io.SEEK_CUR:
            new_pos = self._pos + offset
        elif whence == io.SEEK_END:
            new_pos = self._size + offset
        else:
            raise ValueError(f"Unsupported whence={whence}")
        if new_pos < 0:
            raise OSError(f"Negative seek position {new_pos}")
        self._pos = new_pos
        return self._pos

    def readinto(self, b: bytearray | memoryview) -> int:
        if self._pos >= self._size:
            return 0
        mv = memoryview(b).cast("B")
        n_req = min(len(mv), self._size - self._pos)
        if n_req <= 0:
            return 0

        # Small reads (metadata, B-trees, chunk indices) go through the 64 KiB block cache.
        if n_req <= self.block_size:
            written = 0
            while written < n_req:
                cur = self._pos + written
                blk_idx = cur // self.block_size
                blk_off = cur % self.block_size
                blk = self._get_block(blk_idx)
                take = min(n_req - written, len(blk) - blk_off)
                if take <= 0:
                    break
                mv[written : written + take] = blk[blk_off : blk_off + take]
                written += take
            self._pos += written
            return written

        # Large reads (e.g., compressed coarse-channel payload) bypass metadata cache.
        data = self._fetch_range(self._pos, self._pos + n_req - 1)
        n_got = len(data)
        mv[:n_got] = data
        self._pos += n_got
        return n_got

    def close(self) -> None:
        if not self.closed:
            if self._owns_client:
                self._client.close()
            self._cache.clear()
            super().close()


# ================================================ Pure-NumPy Subband Kernel
@dataclass(frozen=True)
class SubbandData:
    """Single coarse-channel (or subband) filterbank slice with ascending frequencies."""

    data: np.ndarray  # shape (n_ints, n_chans), float64, ascending frequency axis
    freqs_mhz: np.ndarray  # shape (n_chans,), strictly ascending MHz
    fch1_mhz: float
    foff_mhz: float  # original header foff (may be negative for GBT)
    tsamp_s: float
    tstart_mjd: float
    src_raj: float
    src_dej: float
    source_name: str
    coarse_channel_index: int
    channel_offset: int
    nfpc: int | None = None

    @property
    def df_hz(self) -> float:
        return abs(self.foff_mhz) * 1.0e6

    @property
    def n_ints(self) -> int:
        return int(self.data.shape[0])

    @property
    def n_chans(self) -> int:
        return int(self.data.shape[1])


@dataclass(frozen=True)
class DedopplerHit:
    """One peak candidate detected in a single scan's de-doppler search."""

    freq_hz: float  # referenced to scan start tstart_mjd
    drift_hz_s: float
    snr: float
    channel_index: int


@dataclass(frozen=True)
class CadenceTrialResult:
    """Mechanical adjudication outcome for one injected or decoy cadence."""

    recovered: bool
    vetoed_zero_drift: bool
    hit_on1: bool
    passed_on_off: bool
    false_positive: bool
    n_on1_hits: int
    n_passing_events: int
    continuum_rms_on1: float
    r_hi_on1: float


def _decode_attr_str(val: Any) -> str:
    if isinstance(val, (bytes, np.bytes_)):
        return val.decode("utf-8", errors="replace").strip()
    return str(val).strip()


def _infer_nfpc(n_chans: int, foff_mhz: float, attrs: Mapping[str, Any]) -> int:
    """Infer fine channels per coarse channel (1048576 for 0000.h5, 1024 for 0002.h5)."""
    for key in ("nfpc", "n_chans_per_coarse"):
        if key in attrs:
            v = int(attrs[key])
            if v > 0:
                return v
    df_mhz = abs(foff_mhz)
    if df_mhz > 0.0:
        est = round(VEGAS_COARSE_WIDTH_MHZ / df_mhz)
        for cand in (1048576, 1024, est):
            if (
                cand > 0
                and n_chans % cand == 0
                and abs(cand * df_mhz - VEGAS_COARSE_WIDTH_MHZ) < 0.25
            ):
                return cand
    return n_chans


def read_hdf5_coarse_channel(
    source: Path | str | io.RawIOBase,
    f_topo_mhz: float,
    *,
    extract_half_window_mhz: float | None = None,
) -> SubbandData:
    """Read ONLY the single coarse channel containing ``f_topo_mhz`` from a BL HDF5 file.

    Verifies ``fch1``, ``foff``, ``tsamp``, ``tstart``, ``src_raj``, and ``src_dej``.
    Supports ``hdf5plugin`` bitshuffle-LZ4 compressed datasets and both local paths and
    ``KeepAliveHTTPRangeFile`` streams. Normalizes the returned frequency axis to strictly
    ascending order.
    """
    import h5py
    import hdf5plugin  # noqa: F401  # registers bitshuffle-LZ4 filter with HDF5

    with h5py.File(source, "r") as hf:
        if "data" not in hf:
            raise ValueError("HDF5 file missing required 'data' dataset")
        dset = hf["data"]
        attrs = dict(hf.attrs)
        attrs.update(dict(dset.attrs))
        required = ("fch1", "foff", "tsamp", "tstart", "src_raj", "src_dej")
        missing = [k for k in required if k not in attrs]
        if missing:
            raise ValueError(f"HDF5 header missing required attributes: {missing}")

        fch1 = float(attrs["fch1"])
        foff = float(attrs["foff"])
        tsamp = float(attrs["tsamp"])
        tstart = float(attrs["tstart"])
        src_raj = float(attrs["src_raj"])
        src_dej = float(attrs["src_dej"])
        source_name = _decode_attr_str(attrs.get("source_name", ""))
        for name, val in (
            ("fch1", fch1),
            ("foff", foff),
            ("tsamp", tsamp),
            ("tstart", tstart),
            ("src_raj", src_raj),
            ("src_dej", src_dej),
        ):
            if not math.isfinite(val):
                raise ValueError(f"HDF5 header attribute {name!r} is non-finite: {val!r}")
        if foff == 0.0 or tsamp <= 0.0 or tstart <= 0.0:
            raise ValueError(
                f"Invalid HDF5 header values: foff={foff}, tsamp={tsamp}, tstart={tstart}"
            )

        if dset.ndim == 3:
            n_chans = int(dset.shape[2])
        elif dset.ndim == 2:
            n_chans = int(dset.shape[1])
        else:
            raise ValueError(f"Unsupported HDF5 'data' ndim={dset.ndim}, shape={dset.shape}")

        ch_center = round((f_topo_mhz - fch1) / foff)
        if not (0 <= ch_center < n_chans):
            raise ValueError(
                f"f_topo_mhz={f_topo_mhz:.6f} outside file band "
                f"(fch1={fch1:.6f}, foff={foff:.9f}, nchans={n_chans})"
            )

        nfpc = _infer_nfpc(n_chans, foff, attrs)
        coarse_idx = ch_center // nfpc
        c_lo = coarse_idx * nfpc
        c_hi = min(c_lo + nfpc, n_chans)

        if extract_half_window_mhz is not None and extract_half_window_mhz > 0.0:
            half_ch = math.ceil(extract_half_window_mhz / abs(foff))
            c_lo = max(c_lo, ch_center - half_ch)
            c_hi = min(c_hi, ch_center + half_ch + 1)

        raw = np.asarray(
            dset[:, 0, c_lo:c_hi] if dset.ndim == 3 else dset[:, c_lo:c_hi],
            dtype=np.float64,
        )

    freqs_raw = fch1 + (c_lo + np.arange(c_hi - c_lo, dtype=np.float64)) * foff
    if foff < 0.0:
        raw = raw[:, ::-1].copy()
        freqs_asc = freqs_raw[::-1].copy()
    else:
        freqs_asc = freqs_raw

    return SubbandData(
        data=raw,
        freqs_mhz=freqs_asc,
        fch1_mhz=fch1,
        foff_mhz=foff,
        tsamp_s=tsamp,
        tstart_mjd=tstart,
        src_raj=src_raj,
        src_dej=src_dej,
        source_name=source_name,
        coarse_channel_index=int(coarse_idx),
        channel_offset=int(c_lo),
        nfpc=int(nfpc),
    )


def build_rfi_edge_mask(
    subband: SubbandData,
    *,
    edge_fraction: float = DEFAULT_EDGE_MASK_FRACTION,
    notch_mhz: tuple[float, float] = GBT_LBAND_NOTCH_MHZ,
) -> np.ndarray:
    """Frozen RFI, notch, edge, and dead-channel mask (True == valid/unmasked)."""
    n_ch = subband.n_chans
    valid = np.ones(n_ch, dtype=bool)
    # 1. Persistent GBT L-band notch filter.
    valid &= ~((subband.freqs_mhz >= notch_mhz[0]) & (subband.freqs_mhz <= notch_mhz[1]))
    # 2. Coarse-channel polyphase filterbank edges.
    if edge_fraction > 0.0 and n_ch >= 40:
        n_edge = math.floor(n_ch * edge_fraction)
        if n_edge > 0 and 2 * n_edge < n_ch:
            valid[:n_edge] = False
            valid[-n_edge:] = False
    # 3. Dead / non-finite channels (frozen per-cadence quality mask).
    finite_ch = np.all(np.isfinite(subband.data), axis=0)
    nonzero_var = np.ptp(subband.data, axis=0) > 0.0 if subband.n_ints > 1 else np.ones(n_ch, bool)
    valid &= finite_ch & nonzero_var
    return valid


def central_90_stats(values: np.ndarray) -> tuple[float, float]:
    """90th-central-percentile (5%..95%) median and RMS (Enriquez 2017 / turboSETI)."""
    arr = np.asarray(values, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    if arr.size < 4:
        raise ValueError("Insufficient finite samples for 90th-central-percentile RMS")
    lo, hi = np.percentile(arr, [5.0, 95.0])
    central = arr[(arr >= lo) & (arr <= hi)]
    if central.size < 2:
        central = arr
    med = float(np.median(central))
    rms = float(np.std(central))
    if not (math.isfinite(rms) and rms > 0.0):
        rms = float(np.std(arr))
    return med, rms


def measure_hi_noise_ratio(
    subband: SubbandData,
    f_topo_mhz: float,
    *,
    valid_mask: np.ndarray | None = None,
    hi_half_width_mhz: float = 0.25,
    cont_inner_mhz: float = 0.45,
) -> tuple[float, float]:
    """Measure dimensionless ``R_HI(f_topo)`` and zero-drift off-HI continuum RMS.

    Uses per-channel temporal standard deviation across integrations so smooth Galactic
    HI emission structure does not bias the local radiometer noise ratio, and returns
    ``(r_hi, continuum_sum_rms)`` where ``continuum_sum_rms`` is the 90th-central-percentile
    zero-drift RMS of the off-HI continuum channels (``SEFD = 10 Jy`` reference).
    """
    mask = build_rfi_edge_mask(subband) if valid_mask is None else np.asarray(valid_mask, bool)
    df_from_hi = np.abs(subband.freqs_mhz - f_topo_mhz)
    hi_mask = mask & (df_from_hi <= hi_half_width_mhz)
    cont_mask = mask & (df_from_hi >= cont_inner_mhz)
    if np.sum(cont_mask) < 16:
        # Compact synthetic subband fallback: use unmasked outer channels.
        cont_mask = mask & (df_from_hi >= 0.5 * hi_half_width_mhz)
    if np.sum(cont_mask) < 8:
        cont_mask = mask
    if np.sum(hi_mask) < 4:
        hi_mask = mask

    z0 = np.sum(subband.data, axis=0)
    _, cont_sum_rms = central_90_stats(z0[cont_mask])

    if subband.n_ints >= 2:
        ch_std = np.std(subband.data, axis=0, ddof=1)
        med_hi = float(np.median(ch_std[hi_mask]))
        med_cont = float(np.median(ch_std[cont_mask]))
        r_hi = med_hi / med_cont if (math.isfinite(med_cont) and med_cont > 0.0) else float("nan")
    else:
        _, hi_sum_rms = central_90_stats(z0[hi_mask])
        r_hi = hi_sum_rms / cont_sum_rms if cont_sum_rms > 0.0 else float("nan")
    return float(r_hi), float(cont_sum_rms)


def inject_narrowband_signal(
    subband: SubbandData,
    *,
    f_topo_mhz: float,
    drift_hz_s: float,
    eirp_ratio: float,
    continuum_sum_rms: float,
    t_ref_mjd: float,
    snr_ref: float = DEFAULT_ON_SNR_THRESHOLD,
) -> SubbandData:
    """Inject a drifting monochromatic CW signal into a copy of a real archived ON scan.

    Amplitude is scaled strictly from the scan's off-HI continuum RMS (``SEFD = 10 Jy``
    reference) to ``eirp_ratio = EIRP / EIRP_min`` with zero synthetic noise substitution.
    Frequency trajectory is continuous from ``t_ref_mjd`` across all 3 ON scans.
    """
    if eirp_ratio <= 0.0:
        return subband
    if not (math.isfinite(continuum_sum_rms) and continuum_sum_rms > 0.0):
        raise ValueError("continuum_sum_rms must be finite and positive")

    out = subband.data.copy()
    n_ints, n_ch = out.shape
    freqs_hz = subband.freqs_mhz * 1.0e6
    df_hz = subband.df_hz
    f0_hz = float(freqs_hz[0])
    scan_offset_s = (subband.tstart_mjd - t_ref_mjd) * 86400.0
    amp_per_int = (float(eirp_ratio) * float(snr_ref) * float(continuum_sum_rms)) / float(n_ints)

    for k in range(n_ints):
        t_a = scan_offset_s + k * subband.tsamp_s
        t_b = scan_offset_s + (k + 1) * subband.tsamp_s
        fa = f_topo_mhz * 1.0e6 + drift_hz_s * t_a
        fb = f_topo_mhz * 1.0e6 + drift_hz_s * t_b
        lo_f, hi_f = (fa, fb) if fa <= fb else (fb, fa)
        span = hi_f - lo_f
        if span < 1.0e-9:
            c = round((lo_f - f0_hz) / df_hz)
            if 0 <= c < n_ch:
                out[k, c] += amp_per_int
            continue
        c_min = max(0, math.floor((lo_f - f0_hz) / df_hz + 0.5) - 1)
        c_max = min(n_ch - 1, math.ceil((hi_f - f0_hz) / df_hz + 0.5) + 1)
        if c_min > c_max:
            continue
        cs = np.arange(c_min, c_max + 1, dtype=np.int64)
        ch_lo = f0_hz + (cs - 0.5) * df_hz
        ch_hi = f0_hz + (cs + 0.5) * df_hz
        overlap = np.maximum(0.0, np.minimum(hi_f, ch_hi) - np.maximum(lo_f, ch_lo))
        weights = overlap / span
        out[k, cs] += amp_per_int * weights

    return SubbandData(
        data=out,
        freqs_mhz=subband.freqs_mhz,
        fch1_mhz=subband.fch1_mhz,
        foff_mhz=subband.foff_mhz,
        tsamp_s=subband.tsamp_s,
        tstart_mjd=subband.tstart_mjd,
        src_raj=subband.src_raj,
        src_dej=subband.src_dej,
        source_name=subband.source_name,
        coarse_channel_index=subband.coarse_channel_index,
        channel_offset=subband.channel_offset,
        nfpc=subband.nfpc,
    )


def dedoppler_search(
    subband: SubbandData,
    f_center_mhz: float,
    *,
    snr_threshold: float,
    strict_gt: bool = True,
    valid_mask: np.ndarray | None = None,
    half_window_mhz: float = DEFAULT_SEARCH_HALF_WINDOW_MHZ,
    drift_grid_hz_s: np.ndarray = DRIFT_GRID_HZ_S,
) -> list[DedopplerHit]:
    """Vectorized shift-and-add de-doppler search over all 401 drift steps.

    Searches ``[f_center_mhz - half_window_mhz, f_center_mhz + half_window_mhz]`` using
    90th-central-percentile zero-drift RMS and non-maximum suppression so each signal
    produces one peak hit at its true ``(freq_hz, drift_hz_s, snr)``.
    """
    mask = build_rfi_edge_mask(subband) if valid_mask is None else np.asarray(valid_mask, bool)
    in_win = (subband.freqs_mhz >= f_center_mhz - half_window_mhz) & (
        subband.freqs_mhz <= f_center_mhz + half_window_mhz
    )
    win_idx = np.flatnonzero(in_win)
    if win_idx.size < 16:
        win_idx = np.arange(subband.n_chans, dtype=np.int64)

    w_lo = int(win_idx[0])
    w_hi = int(win_idx[-1]) + 1
    win_data = subband.data[:, w_lo:w_hi]
    win_freqs_hz = subband.freqs_mhz[w_lo:w_hi] * 1.0e6
    win_mask = mask[w_lo:w_hi]
    n_ints, n_win = win_data.shape
    if n_win < 8 or int(np.sum(win_mask)) < 8:
        return []

    z0 = np.sum(win_data, axis=0)
    z0_med, z0_rms = central_90_stats(z0[win_mask])
    if not (math.isfinite(z0_rms) and z0_rms > 0.0):
        return []

    # Replace masked channels with per-integration continuum median so shifts never inject NaNs.
    clean = win_data.astype(np.float32, copy=True)
    if not np.all(win_mask):
        clean[:, ~win_mask] = np.float32(z0_med / float(n_ints))

    df_hz = subband.df_hz
    t_steps = np.arange(n_ints, dtype=np.float64) * subband.tsamp_s
    max_abs_drift = float(np.max(np.abs(drift_grid_hz_s)))
    pad = math.ceil(max_abs_drift * float(t_steps[-1]) / df_hz) if n_ints > 1 else 0
    if 2 * pad + 4 >= n_win:
        pad = max(0, (n_win - 4) // 2)
    n_core = n_win - 2 * pad
    core_mask = win_mask[pad : pad + n_core]

    best_snr = np.full(n_core, -np.inf, dtype=np.float64)
    best_drift = np.zeros(n_core, dtype=np.float64)
    acc = np.empty(n_core, dtype=np.float32)
    inv_rms = 1.0 / z0_rms
    med_f32 = np.float32(z0_med)

    for d_val in drift_grid_hz_s:
        d = float(d_val)
        shifts = np.rint(d * t_steps / df_hz).astype(np.int64)
        # Clamp shifts to [-pad, pad] for compact unit-test arrays.
        if pad > 0:
            shifts = np.clip(shifts, -pad, pad)
        else:
            shifts.fill(0)
        acc.fill(0.0)
        for k in range(n_ints):
            s = int(shifts[k])
            acc += clean[k, pad + s : pad + s + n_core]
        snr_row = (acc.astype(np.float64) - float(med_f32)) * inv_rms
        improved = snr_row > best_snr
        if np.any(improved):
            best_snr[improved] = snr_row[improved]
            best_drift[improved] = d

    best_snr[~core_mask] = -np.inf
    cand_local = (
        np.flatnonzero(best_snr > snr_threshold)
        if strict_gt
        else np.flatnonzero(best_snr >= snr_threshold)
    )
    if cand_local.size == 0:
        return []

    # Greedy non-maximum suppression so each signal produces one peak hit at its true drift.
    order = cand_local[np.argsort(best_snr[cand_local])[::-1]]
    suppressed = np.zeros(n_core, dtype=bool)
    hits: list[DedopplerHit] = []
    span_t = float(t_steps[-1]) if n_ints > 1 else 0.0
    for idx in order:
        i = int(idx)
        if suppressed[i]:
            continue
        d_peak = float(best_drift[i])
        snr_peak = float(best_snr[i])
        # Reference frequency to scan start tstart_mjd (k=0 integration starts at t=0,
        # midpoint at 0.5*tsamp_s).
        f_peak_hz = float(win_freqs_hz[pad + i]) - 0.5 * subband.tsamp_s * d_peak
        hits.append(
            DedopplerHit(
                freq_hz=f_peak_hz,
                drift_hz_s=d_peak,
                snr=snr_peak,
                channel_index=int(w_lo + pad + i),
            )
        )
        supp_hz = min(
            DEFAULT_OFF_VETO_WINDOW_HZ,
            max(RECOVERY_FREQ_TOL_HZ, abs(d_peak) * span_t + 2.0 * df_hz),
        )
        supp_ch = max(1, math.ceil(supp_hz / df_hz))
        s_lo = max(0, i - supp_ch)
        s_hi = min(n_core, i + supp_ch + 1)
        suppressed[s_lo:s_hi] = True
    return hits


def adjudicate_cadence(
    on_scans: Sequence[SubbandData],
    off_scans: Sequence[SubbandData],
    *,
    f_topo_mhz: float,
    drift_topo_hz_s: float | None = None,
    eirp_ratio: float = 0.0,
    on_snr_threshold: float = DEFAULT_ON_SNR_THRESHOLD,
    off_snr_threshold: float = DEFAULT_OFF_SNR_THRESHOLD,
    off_veto_window_hz: float = DEFAULT_OFF_VETO_WINDOW_HZ,
    zero_drift_veto_hz_s: float = DEFAULT_ZERO_DRIFT_VETO_HZ_S,
    half_window_mhz: float = DEFAULT_SEARCH_HALF_WINDOW_MHZ,
    drift_grid_hz_s: np.ndarray = DRIFT_GRID_HZ_S,
) -> CadenceTrialResult:
    """Run Enriquez et al. (2017) Sec. III.B injection, de-doppler & mechanical adjudication.

    Stages (frozen, zero post-hoc retuning):
    1. Frozen RFI / edge / dead-channel mask on all 6 scans (3 ON + 3 OFF).
    2. If ``eirp_ratio > 0``, inject CW tone into real ON1/ON2/ON3 scaled from each ON
       scan's off-HI continuum RMS (``SEFD = 10 Jy`` reference); zero injection in OFF scans.
    3. Vectorized 401-step de-doppler search over ``[-2.0, +2.0] Hz/s`` on ``±0.5 MHz``
       around ``f_topo_mhz`` using 90th-central-percentile zero-drift RMS.
    4. Zero-drift veto (``|drift| < 0.01 Hz/s``) -> ON ``S/N > 25`` -> OFF ``S/N >= 20``
       within ``±600 Hz`` veto -> 3-ON trajectory consistency (``±2 * |drift| * dt``).
    5. Injected trial recovers iff a passing event lands within
       ``(±15 Hz, ±0.03 Hz/s)`` of ``(f_topo, drift_topo)``; zero-injection decoy is a
       false positive iff any event passes in the window.
    """
    if len(on_scans) != 3 or len(off_scans) != 3:
        raise ValueError(
            f"Cadence requires exactly 3 ON and 3 OFF scans (got {len(on_scans)} ON, "
            f"{len(off_scans)} OFF)"
        )
    is_injection = eirp_ratio > 0.0
    if is_injection and drift_topo_hz_s is None:
        raise ValueError("drift_topo_hz_s is required when eirp_ratio > 0")

    t_ref_mjd = on_scans[0].tstart_mjd
    on_masks = [build_rfi_edge_mask(s) for s in on_scans]
    off_masks = [build_rfi_edge_mask(s) for s in off_scans]

    r_hi_on1, cont_rms_on1 = measure_hi_noise_ratio(on_scans[0], f_topo_mhz, valid_mask=on_masks[0])

    working_on: list[SubbandData] = []
    for idx, scan in enumerate(on_scans):
        if is_injection:
            _, cont_rms = (
                (r_hi_on1, cont_rms_on1)
                if idx == 0
                else measure_hi_noise_ratio(scan, f_topo_mhz, valid_mask=on_masks[idx])
            )
            assert drift_topo_hz_s is not None
            working_on.append(
                inject_narrowband_signal(
                    scan,
                    f_topo_mhz=f_topo_mhz,
                    drift_hz_s=drift_topo_hz_s,
                    eirp_ratio=eirp_ratio,
                    continuum_sum_rms=cont_rms,
                    t_ref_mjd=t_ref_mjd,
                    snr_ref=on_snr_threshold,
                )
            )
        else:
            working_on.append(scan)

    on_hits = [
        dedoppler_search(
            s,
            f_topo_mhz,
            snr_threshold=on_snr_threshold,
            strict_gt=True,
            valid_mask=m,
            half_window_mhz=half_window_mhz,
            drift_grid_hz_s=drift_grid_hz_s,
        )
        for s, m in zip(working_on, on_masks, strict=True)
    ]
    off_hits = [
        dedoppler_search(
            s,
            f_topo_mhz,
            snr_threshold=off_snr_threshold,
            strict_gt=False,
            valid_mask=m,
            half_window_mhz=half_window_mhz,
            drift_grid_hz_s=drift_grid_hz_s,
        )
        for s, m in zip(off_scans, off_masks, strict=True)
    ]

    f_topo_hz = f_topo_mhz * 1.0e6
    on1_all = on_hits[0]
    on1_zero_drift = [h for h in on1_all if abs(h.drift_hz_s) < zero_drift_veto_hz_s]
    on1_nonzero = [h for h in on1_all if abs(h.drift_hz_s) >= zero_drift_veto_hz_s]

    def _matches_injection(h: DedopplerHit) -> bool:
        assert drift_topo_hz_s is not None
        return (
            abs(h.freq_hz - f_topo_hz) <= RECOVERY_FREQ_TOL_HZ
            and abs(h.drift_hz_s - drift_topo_hz_s) <= RECOVERY_DRIFT_TOL_HZ_S
        )

    vetoed_zero_drift = False
    if is_injection:
        assert drift_topo_hz_s is not None
        if abs(drift_topo_hz_s) < zero_drift_veto_hz_s or any(
            abs(h.freq_hz - f_topo_hz) <= RECOVERY_FREQ_TOL_HZ for h in on1_zero_drift
        ):
            vetoed_zero_drift = True

    hit_on1_inj = is_injection and any(_matches_injection(h) for h in on1_nonzero)

    # OFF veto: discard any ON1 hit that has an OFF hit (S/N >= 20) within ±600 Hz of
    # its predicted trajectory in any of the 3 OFF scans.
    on1_after_off: list[DedopplerHit] = []
    for h in on1_nonzero:
        vetoed = False
        for off_scan, ohits in zip(off_scans, off_hits, strict=True):
            dt_off = (off_scan.tstart_mjd - t_ref_mjd) * 86400.0
            f_pred_off = h.freq_hz + h.drift_hz_s * dt_off
            if any(abs(oh.freq_hz - f_pred_off) <= off_veto_window_hz for oh in ohits):
                vetoed = True
                break
        if not vetoed:
            on1_after_off.append(h)

    passed_on_off_inj = is_injection and any(_matches_injection(h) for h in on1_after_off)

    # 3-ON trajectory consistency: event must appear in ON2 and ON3 within ±2*|drift|*Δt
    # (with a 2-channel floor for compact synthetic dt intervals) and non-zero drift.
    passing_events: list[DedopplerHit] = []
    df_hz = working_on[0].df_hz
    for h in on1_after_off:
        consistent = True
        for on_k, khits in zip(working_on[1:], on_hits[1:], strict=True):
            dt_on = (on_k.tstart_mjd - t_ref_mjd) * 86400.0
            f_pred_on = h.freq_hz + h.drift_hz_s * dt_on
            tol_hz = max(2.0 * abs(h.drift_hz_s) * abs(dt_on), 2.0 * df_hz)
            if not any(
                abs(kh.drift_hz_s) >= zero_drift_veto_hz_s and abs(kh.freq_hz - f_pred_on) <= tol_hz
                for kh in khits
            ):
                consistent = False
                break
        if consistent:
            passing_events.append(h)

    recovered = is_injection and any(_matches_injection(h) for h in passing_events)
    false_positive = (not is_injection) and (len(passing_events) > 0)

    # Enforce monotone attrition invariant on the injected signal.
    if recovered:
        passed_on_off_inj = True
        hit_on1_inj = True
    elif passed_on_off_inj:
        hit_on1_inj = True

    return CadenceTrialResult(
        recovered=bool(recovered),
        vetoed_zero_drift=bool(vetoed_zero_drift),
        hit_on1=bool(hit_on1_inj),
        passed_on_off=bool(passed_on_off_inj),
        false_positive=bool(false_positive),
        n_on1_hits=len(on1_nonzero),
        n_passing_events=len(passing_events),
        continuum_rms_on1=float(cont_rms_on1),
        r_hi_on1=float(r_hi_on1),
    )


# =========================================== Live BL API & Cadence Assembly
_BL_H5_FILENAME_RE = re.compile(
    r"^(?P<node_prefix>(?:[A-Za-z0-9._-]+_)*?)"
    r"(?P<session_prefix>guppi_\d{5})_"
    r"(?P<seconds>\d+)_"
    r"(?P<target>.+?)_"
    r"(?P<scan>\d{4})\.gpuspec\.(?P<product>0000|0002)\.h5$",
    re.IGNORECASE,
)
_NGINX_HREF_RE = re.compile(
    r"""href=["']([^"']+\.gpuspec\.(?:0000|0002)\.h5)["']""",
    re.IGNORECASE,
)


def _normalize_target_key(name: str) -> str:
    return "".join(ch for ch in name.upper() if ch.isalnum())


def parse_bl_h5_filename(filename: str) -> dict[str, Any] | None:
    """Parse a BL GBT ``.gpuspec.(0000|0002).h5`` filename into scan metadata."""
    base = filename.rsplit("/", 1)[-1]
    m = _BL_H5_FILENAME_RE.match(base)
    if m is None:
        return None
    return {
        "filename": base,
        "node_prefix": m.group("node_prefix"),
        "session_prefix": m.group("session_prefix").lower(),
        "seconds": int(m.group("seconds")),
        "target": m.group("target"),
        "target_key": _normalize_target_key(m.group("target")),
        "scan": int(m.group("scan")),
        "product": m.group("product"),
    }


def parse_nginx_h5_directory_html(html: str, dir_url: str) -> list[dict[str, Any]]:
    """Extract parsed ``.gpuspec.0000.h5`` and ``.gpuspec.0002.h5`` entries from nginx HTML."""
    base_dir = dir_url if dir_url.endswith("/") else dir_url + "/"
    seen: set[str] = set()
    entries: list[dict[str, Any]] = []
    for href in _NGINX_HREF_RE.findall(html):
        full_url = urljoin(base_dir, href)
        if full_url in seen:
            continue
        meta = parse_bl_h5_filename(href)
        if meta is None:
            continue
        seen.add(full_url)
        entries.append({**meta, "url": full_url})
    return entries


class SessionDirectoryCache:
    """Thread-safe in-memory cache of parsed nginx directory listings keyed by session URL.

    Ensures each ``bldata.berkeley.edu/pipeline/<session>/holding/`` index is fetched at
    most once across all 692 targets, even under ``ThreadPoolExecutor``.
    """

    def __init__(self) -> None:
        self._meta_lock = threading.Lock()
        self._url_locks: dict[str, threading.Lock] = {}
        self._entries: dict[str, list[dict[str, Any]]] = {}

    @property
    def n_cached(self) -> int:
        with self._meta_lock:
            return len(self._entries)

    def get_entries(self, dir_url: str, client: Any) -> list[dict[str, Any]]:
        key = dir_url if dir_url.endswith("/") else dir_url + "/"
        with self._meta_lock:
            cached = self._entries.get(key)
            if cached is not None:
                return cached
            url_lock = self._url_locks.setdefault(key, threading.Lock())
        with url_lock:
            with self._meta_lock:
                cached = self._entries.get(key)
                if cached is not None:
                    return cached
            resp = client.get(key)
            resp.raise_for_status()
            parsed = parse_nginx_h5_directory_html(resp.text, key)
            with self._meta_lock:
                self._entries[key] = parsed
            return parsed


def _filter_ee17_lband_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Filter BL Open Data API rows locally to Enriquez-epoch L-band 0000/0002 HDF5 files."""
    filtered: list[dict[str, Any]] = []
    for r in rows:
        url = str(r.get("url") or r.get("file_url") or "").strip()
        if not url.lower().endswith(".h5"):
            continue
        try:
            cf = float(r["center_freq"])
            mjd = float(r["mjd"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (BL_FREQ_FILTER_MHZ[0] <= cf <= BL_FREQ_FILTER_MHZ[1]):
            continue
        if not (BL_MJD_FILTER_RANGE[0] <= mjd <= BL_MJD_FILTER_RANGE[1]):
            continue
        product = "0000" if url.endswith("0000.h5") else ("0002" if url.endswith("0002.h5") else "")
        if not product:
            continue
        filtered.append(
            {
                "url": url,
                "product": product,
                "target": str(r.get("target") or ""),
                "mjd": mjd,
                "center_freq": cf,
                "md5sum": str(r.get("md5sum") or ""),
                "size": int(r.get("size") or 0),
            }
        )
    return filtered


def _discover_abacad_cadences(
    target_name: str,
    on_rows_0000: Sequence[Mapping[str, Any]],
    *,
    client: Any | None,
    session_cache: SessionDirectoryCache | None,
) -> list[dict[str, Any]]:
    """Pair 3-ON ``(s, s+2, s+4)`` scans with ``(s+1, s+3, s+5)`` OFF scans via session index.

    For Enriquez-epoch ``ABACAD`` cadences, the ``B``, ``C``, ``D`` OFF scans are distinct
    nearby stars in the same ``bldata.berkeley.edu/pipeline/<session>/holding/`` directory
    and are therefore absent from single-target API queries.
    """
    if client is None:
        return []
    cache = session_cache if session_cache is not None else SessionDirectoryCache()
    tgt_key = _normalize_target_key(target_name)

    # Group ON 0000.h5 scans by (directory_url, node_prefix, session_prefix).
    groups: dict[tuple[str, str, str], dict[int, dict[str, Any]]] = {}
    for row in on_rows_0000:
        if _normalize_target_key(str(row["target"])) != tgt_key:
            continue
        url = str(row["url"])
        if "/" not in url:
            continue
        dir_url, fname = url.rsplit("/", 1)
        dir_url = dir_url + "/"
        meta = parse_bl_h5_filename(fname)
        if meta is None or meta["product"] != "0000":
            continue
        gkey = (dir_url, meta["node_prefix"], meta["session_prefix"])
        scan_map = groups.setdefault(gkey, {})
        scan_num = int(meta["scan"])
        if scan_num not in scan_map or float(row["mjd"]) < float(scan_map[scan_num]["mjd"]):
            scan_map[scan_num] = {**row, **meta, "dir_url": dir_url}

    discovered: list[dict[str, Any]] = []
    for (dir_url, node_prefix, session_prefix), scan_map in sorted(groups.items()):
        scans_sorted = sorted(scan_map)
        if len(scans_sorted) < 3:
            continue
        triples: list[tuple[int, int, int]] = []
        used: set[int] = set()
        for s in scans_sorted:
            if s in used:
                continue
            if (s + 2) in scan_map and (s + 4) in scan_map:
                mjd_span = float(scan_map[s + 4]["mjd"]) - float(scan_map[s]["mjd"])
                if mjd_span <= 0.08:
                    triples.append((s, s + 2, s + 4))
                    used.update((s, s + 2, s + 4))
        if not triples:
            continue

        dir_entries = cache.get_entries(dir_url, client)
        # Index directory entries by (product, node_prefix, session_prefix, scan)
        # and fallback (product, session_prefix, scan).
        exact_idx: dict[tuple[str, str, str, int], dict[str, Any]] = {}
        fallback_idx: dict[tuple[str, str, int], dict[str, Any]] = {}
        for ent in dir_entries:
            ek = (ent["product"], ent["node_prefix"], ent["session_prefix"], int(ent["scan"]))
            fk = (ent["product"], ent["session_prefix"], int(ent["scan"]))
            exact_idx.setdefault(ek, ent)
            fallback_idx.setdefault(fk, ent)

        def _lookup(
            prod: str,
            scan_num: int,
            *,
            _np: str = node_prefix,
            _sp: str = session_prefix,
            _exact: dict[tuple[str, str, str, int], dict[str, Any]] = exact_idx,
            _fb: dict[tuple[str, str, int], dict[str, Any]] = fallback_idx,
        ) -> dict[str, Any] | None:
            return _exact.get((prod, _np, _sp, scan_num)) or _fb.get((prod, _sp, scan_num))

        for s0, s2, s4 in triples:
            off_scans_0000 = [
                _lookup("0000", s0 + 1),
                _lookup("0000", s2 + 1),
                _lookup("0000", s4 + 1),
            ]
            if any(x is None for x in off_scans_0000):
                continue
            off_list = [x for x in off_scans_0000 if x is not None]
            # Verify every OFF scan has a different target than ON and shares guppi_<mjd>.
            if any(
                x["target_key"] == tgt_key or x["session_prefix"] != session_prefix
                for x in off_list
            ):
                continue
            on_urls_0000 = [
                str(scan_map[s0]["url"]),
                str(scan_map[s2]["url"]),
                str(scan_map[s4]["url"]),
            ]
            off_urls_0000 = [str(x["url"]) for x in off_list]
            on_0002 = [_lookup("0002", s0), _lookup("0002", s2), _lookup("0002", s4)]
            off_0002 = [_lookup("0002", s0 + 1), _lookup("0002", s2 + 1), _lookup("0002", s4 + 1)]
            on_urls_0002 = [str(x["url"]) for x in on_0002] if all(on_0002) else []
            off_urls_0002 = [str(x["url"]) for x in off_0002] if all(off_0002) else []
            off_keys = tuple(x["target_key"] for x in off_list)
            pattern = (
                "ABABAB" if len(set(off_keys)) == 1 and off_keys[0].endswith("OFF") else "ABACAD"
            )
            discovered.append(
                {
                    "target_name": target_name,
                    "pattern": pattern,
                    "mjd_start": float(scan_map[s0]["mjd"]),
                    "center_freq": float(scan_map[s0]["center_freq"]),
                    "on_urls_0000": on_urls_0000,
                    "off_urls_0000": off_urls_0000,
                    "on_urls_0002": on_urls_0002,
                    "off_urls_0002": off_urls_0002,
                }
            )
    return discovered


def _sort_cadences_hi_first(cadences: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Prefer full-band spliced or HI-band-centered cadences first, then earliest MJD."""

    def _key(c: Mapping[str, Any]) -> tuple[int, float, float]:
        first_url = str(c["on_urls_0000"][0]).lower() if c.get("on_urls_0000") else ""
        is_spliced = 0 if "spliced" in first_url else 1
        cf = c.get("center_freq")
        cf_dist = abs(float(cf) - HI_REST_FREQUENCY_MHZ) if cf is not None else 0.0
        return (is_spliced, cf_dist, float(c["mjd_start"]))

    return sorted(cadences, key=_key)


def _discover_target_cadences(
    target_name: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    client: Any | None = None,
    session_cache: SessionDirectoryCache | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Assemble valid 6-scan ``ABABAB`` / ``ABACAD`` cadences and diagnostic failure reason."""
    if not rows:
        return [], "no_api_rows"
    filtered = _filter_ee17_lband_rows(rows)
    by_product: dict[str, list[dict[str, Any]]] = {"0000": [], "0002": []}
    for item in filtered:
        by_product[item["product"]].append(item)
    if not by_product["0000"]:
        return [], "no_ee17_lband_0000"

    tgt_key = _normalize_target_key(target_name)
    for lst in by_product.values():
        lst.sort(key=lambda x: (x["mjd"], x["url"]))

    def _find_six_scan_sequences(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seqs: list[dict[str, Any]] = []
        used_until = -1
        for i in range(len(items) - 5):
            if i <= used_until:
                continue
            window = items[i : i + 6]
            # Total 6-scan cadence spans ~30-45 min (<= 1.5 hours = 0.0625 days).
            if window[-1]["mjd"] - window[0]["mjd"] > 0.08:
                continue
            keys = [_normalize_target_key(x["target"]) for x in window]
            if keys[0] != tgt_key or keys[2] != tgt_key or keys[4] != tgt_key:
                continue
            off_keys = (keys[1], keys[3], keys[5])
            if any(ok == tgt_key for ok in off_keys):
                continue
            if len(set(off_keys)) == 3:
                pattern = "ABACAD"
            elif len(set(off_keys)) == 1:
                pattern = "ABABAB"
            else:
                continue
            seqs.append(
                {
                    "pattern": pattern,
                    "mjd_start": window[0]["mjd"],
                    "center_freq": window[0]["center_freq"],
                    "on_urls": [window[0]["url"], window[2]["url"], window[4]["url"]],
                    "off_urls": [window[1]["url"], window[3]["url"], window[5]["url"]],
                    "on_mjds": [window[0]["mjd"], window[2]["mjd"], window[4]["mjd"]],
                    "off_mjds": [window[1]["mjd"], window[3]["mjd"], window[5]["mjd"]],
                }
            )
            used_until = i + 5
        return seqs

    cads_0000 = _find_six_scan_sequences(by_product["0000"])
    cads_0002 = _find_six_scan_sequences(by_product["0002"])
    # Pair 0000 and 0002 cadences by matching start MJD within 10 seconds.
    paired: list[dict[str, Any]] = []
    for c0 in cads_0000:
        match_0002 = next(
            (c2 for c2 in cads_0002 if abs(c2["mjd_start"] - c0["mjd_start"]) < 10.0 / 86400.0),
            None,
        )
        paired.append(
            {
                "target_name": target_name,
                "pattern": c0["pattern"],
                "mjd_start": c0["mjd_start"],
                "center_freq": c0["center_freq"],
                "on_urls_0000": c0["on_urls"],
                "off_urls_0000": c0["off_urls"],
                "on_urls_0002": match_0002["on_urls"] if match_0002 else [],
                "off_urls_0002": match_0002["off_urls"] if match_0002 else [],
            }
        )

    if not paired:
        abacad = _discover_abacad_cadences(
            target_name,
            by_product["0000"],
            client=client,
            session_cache=session_cache,
        )
        paired.extend(abacad)

    if not paired:
        return [], "incomplete_cadence"
    return _sort_cadences_hi_first(paired), None


def _parse_cadences_from_api_rows(
    target_name: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    client: Any | None = None,
    session_cache: SessionDirectoryCache | None = None,
) -> list[dict[str, Any]]:
    """Filter BL Open Data API rows locally and assemble valid 6-scan ABACAD/ABABAB cadences."""
    cadences, _ = _discover_target_cadences(
        target_name, rows, client=client, session_cache=session_cache
    )
    return cadences


def _query_bl_opendata_target(client: Any, target_name: str) -> list[dict[str, Any]]:
    """Query Breakthrough Listen Open Data API with limit=500 for one target."""
    queries = [target_name, target_name.replace(" ", "")]
    seen_urls: set[str] = set()
    rows: list[dict[str, Any]] = []
    for q in dict.fromkeys(queries):
        resp = client.get(
            BL_OPENDATA_QUERY_URL,
            params={"target": q, "limit": BL_API_LIMIT},
        )
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data", payload) if isinstance(payload, dict) else payload
        if not isinstance(data, list):
            continue
        for item in data:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or item.get("file_url") or "")
            if url and url not in seen_urls:
                seen_urls.add(url)
                rows.append(item)
    return rows


def _angular_sep_arcsec(ra1_deg: float, dec1_deg: float, ra2_deg: float, dec2_deg: float) -> float:
    c1 = SkyCoord(ra=ra1_deg * u.deg, dec=dec1_deg * u.deg, frame="icrs")
    c2 = SkyCoord(ra=ra2_deg * u.deg, dec=dec2_deg * u.deg, frame="icrs")
    return float(c1.separation(c2).to_value(u.arcsec))


def _format_fetch_error(exc: Exception) -> str:
    msg = f"{type(exc).__name__}:{exc}".replace("\n", " ").strip()
    return f"fetch_error:{msg[:200]}"


def run_census_hi(
    root: Path,
    work_dir: Path,
    *,
    workers: int = 4,
    client_factory: Callable[[], Any] | None = None,
) -> Path:
    """Execute ``--census-hi``: measure ``R_HI(f_topo)`` from ``0002.h5`` for all 692 targets."""
    import httpx

    work_dir.mkdir(parents=True, exist_ok=True)
    census_path = work_dir / "census_hi.json"
    graph = load_factor_graph(root)
    sv = graph.surveys[SURVEY_ID]
    targets = load_targets(sv, graph.root)
    corrections, minus_zero, overlay_sha = load_pointing_overlay_tables(graph.root)
    audit_names = set(corrections) | set(minus_zero)

    state: dict[str, Any]
    if census_path.is_file():
        state = json.loads(census_path.read_text(encoding="utf-8"))
        entries: dict[str, dict[str, Any]] = dict(state.get("targets", {}))
        query_start = str(
            state.get("archive_query_window_utc", [_utc_now_iso(), _utc_now_iso()])[0]
        )
    else:
        entries = {}
        query_start = _utc_now_iso()

    lock = threading.Lock()
    session_cache = SessionDirectoryCache()
    make_client = client_factory or (
        lambda: httpx.Client(http2=False, follow_redirects=True, timeout=60.0)
    )
    todo: list[tuple[int, str, float, float, float, float]] = []
    for idx in range(len(targets)):
        tname = str(targets.names[idx])
        if tname in entries:
            continue
        cat_ra = float(targets.ra_deg[idx])
        cat_dec = float(targets.dec_deg[idx])
        if tname in corrections:
            eff_ra = float(corrections[tname]["true_ra_deg"])
            eff_dec = float(corrections[tname]["true_dec_deg"])
        else:
            eff_ra, eff_dec = cat_ra, cat_dec
        todo.append((idx, tname, cat_ra, cat_dec, eff_ra, eff_dec))

    def _unobserved_entry(
        idx: int, tname: str, reason: str, *, cadences: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        return {
            "index": idx,
            "target_name": tname,
            "stratum": FIXED_POWER_UNOBSERVED_STRATUM,
            "reason": reason,
            "r_hi": None,
            "cadences": cadences or [],
            "header_audit": None,
        }

    def _process_one(item: tuple[int, str, float, float, float, float]) -> dict[str, Any]:
        idx, tname, cat_ra, cat_dec, eff_ra, eff_dec = item
        try:
            with make_client() as client:
                rows = _query_bl_opendata_target(client, tname)
                cadences, reason = _discover_target_cadences(
                    tname, rows, client=client, session_cache=session_cache
                )
                if not cadences:
                    return _unobserved_entry(idx, tname, reason or "incomplete_cadence")
                cad0 = cadences[0]
                shift = gbt_topocentric_hi_shift(eff_ra, eff_dec, float(cad0["mjd_start"]))
                f_topo_mhz = float(shift["topocentric_frequency_mhz"])
                probe_url = (
                    cad0["on_urls_0002"][0] if cad0["on_urls_0002"] else cad0["on_urls_0000"][0]
                )
                with KeepAliveHTTPRangeFile(probe_url, client=client) as rf:
                    sub = read_hdf5_coarse_channel(rf, f_topo_mhz)
                r_hi, _ = measure_hi_noise_ratio(sub, f_topo_mhz)
                tier = classify_hi_noise_tier(r_hi)
                if tier == FIXED_POWER_UNOBSERVED_STRATUM:
                    return _unobserved_entry(idx, tname, "non_finite_r_hi", cadences=cadences)
                audit_rec = None
                if tname in audit_names:
                    hdr_ra_deg = sub.src_raj * 15.0 if abs(sub.src_raj) <= 24.0 else sub.src_raj
                    hdr_dec_deg = sub.src_dej
                    audit_rec = {
                        "target_name": tname,
                        "audit_group": (
                            "isaacson_minus_10" if tname in corrections else "enriquez_minus_00"
                        ),
                        "header_src_raj_raw": sub.src_raj,
                        "header_ra_deg": hdr_ra_deg,
                        "header_src_dej_deg": hdr_dec_deg,
                        "catalog_ra_deg": cat_ra,
                        "catalog_dec_deg": cat_dec,
                        "true_ra_deg": eff_ra,
                        "true_dec_deg": eff_dec,
                        "sep_from_true_arcsec": _angular_sep_arcsec(
                            hdr_ra_deg, hdr_dec_deg, eff_ra, eff_dec
                        ),
                        "sep_from_catalog_arcsec": _angular_sep_arcsec(
                            hdr_ra_deg, hdr_dec_deg, cat_ra, cat_dec
                        ),
                        "source_url": probe_url,
                    }
                return {
                    "index": idx,
                    "target_name": tname,
                    "stratum": tier,
                    "r_hi": r_hi if math.isfinite(r_hi) else None,
                    "f_topo_mhz": f_topo_mhz,
                    "topocentric_drift_hz_s": float(shift["topocentric_drift_hz_s"]),
                    "cadences": cadences,
                    "header_audit": audit_rec,
                }
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:
            return _unobserved_entry(idx, tname, _format_fetch_error(exc))

    def _save_snapshot() -> None:
        target_stratum = [
            str(entries[str(targets.names[i])]["stratum"])
            if str(targets.names[i]) in entries
            else FIXED_POWER_UNOBSERVED_STRATUM
            for i in range(len(targets))
        ]
        manifest_payload = [
            {
                "target_name": str(targets.names[i]),
                "cadences": entries[str(targets.names[i])]["cadences"]
                if str(targets.names[i]) in entries
                else [],
            }
            for i in range(len(targets))
        ]
        manifest_sha = hashlib.sha256(
            json.dumps(manifest_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        header_audit = [
            entries[str(targets.names[i])]["header_audit"]
            for i in range(len(targets))
            if str(targets.names[i]) in entries
            and entries[str(targets.names[i])].get("header_audit") is not None
        ]
        snapshot = {
            "schema_version": 1,
            "survey_id": sv.id,
            "catalog_sha256": sv.catalog_sha256,
            "pointing_overlay_sha256": overlay_sha,
            "hi_noise_tier_thresholds": dict(DEFAULT_HI_NOISE_TIER_THRESHOLDS),
            "archive_query_window_utc": [query_start, _utc_now_iso()],
            "cadence_manifest_sha256": manifest_sha,
            "n_completed": len(entries),
            "n_total": len(targets),
            "target_stratum": target_stratum,
            "pointing_header_audit": header_audit,
            "targets": entries,
        }
        atomic_write_json(census_path, snapshot)

    def _log_progress() -> None:
        n_done = len(entries)
        n_total = len(targets)
        if n_done % 25 == 0 or n_done == n_total:
            n_q = sum(1 for r in entries.values() if r["stratum"] == "quiet_off_plane")
            n_m = sum(1 for r in entries.values() if r["stratum"] == "moderate_hi")
            n_b = sum(1 for r in entries.values() if r["stratum"] == "bright_hi_plane")
            n_u = sum(1 for r in entries.values() if r["stratum"] == FIXED_POWER_UNOBSERVED_STRATUM)
            print(
                f"[census-hi] {n_done}/{n_total} completed | observed={n_q + n_m + n_b} "
                f"(quiet={n_q} moderate={n_m} bright={n_b}) | unobserved={n_u} | "
                f"cached_sessions={session_cache.n_cached}",
                flush=True,
            )

    if todo:
        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
            futs = {pool.submit(_process_one, item): item[1] for item in todo}
            for fut in as_completed(futs):
                rec = fut.result()
                with lock:
                    entries[rec["target_name"]] = rec
                    _save_snapshot()
                    _log_progress()
    else:
        _save_snapshot()
        _log_progress()
    return census_path


# ===================================================== Blinding State Freeze
def build_default_pipeline_rules(
    channelization_hz: float = VEGAS_FINE_CHANNEL_HZ,
) -> dict[str, Any]:
    """Canonical frozen pipeline rules matching ``spec.json`` and Enriquez (2017) Sec. III.B."""
    return {
        "channelization_hz": float(channelization_hz),
        "drift_rate_range_hz_s": list(DEFAULT_DRIFT_RANGE_HZ_S),
        "snr_threshold": float(DEFAULT_ON_SNR_THRESHOLD),
        "off_snr_threshold": float(DEFAULT_OFF_SNR_THRESHOLD),
        "off_veto_window_hz": float(DEFAULT_OFF_VETO_WINDOW_HZ),
        "cadence_patterns": list(CADENCE_PATTERNS),
        "hi_noise_tier_thresholds": dict(DEFAULT_HI_NOISE_TIER_THRESHOLDS),
        "rfi_mask_spec": (
            "GBT L-band persistent notch (1200-1341 MHz) + 5% coarse-channel edge + "
            "per-cadence dead/non-finite channel mask frozen before injection"
        ),
        "on_off_veto": (
            "Enriquez (2017) Sec. III.B dual-SNR ON/OFF spatial filter (ABACAD/ABABAB: "
            "ON S/N > 25 in all 3 ON scans with 3-ON trajectory consistency, vetoed if "
            "OFF S/N >= 20 within +/-600 Hz)"
        ),
        "zero_drift_veto_checked": True,
        "topocentric_hi_shift_applied": True,
        "zero_drift_veto_hz_s": float(DEFAULT_ZERO_DRIFT_VETO_HZ_S),
    }


def run_freeze_state(
    root: Path,
    work_dir: Path,
    *,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Execute ``--freeze-state``: verify clean commit & freeze spec + catalog + rules."""
    work_dir.mkdir(parents=True, exist_ok=True)
    freeze_path = work_dir / "frozen_state.json"
    if freeze_path.is_file():
        raise LeakageError(
            f"frozen_state.json already exists at {freeze_path}; refusing to overwrite a frozen "
            "blinding state (delete or use a fresh --work-dir only before any live injection)"
        )

    git_sha, git_head = git_state(root)
    if (
        git_sha != git_head
        or len(git_sha) != 40
        or not all(c in "0123456789abcdef" for c in git_sha)
    ):
        raise ProvenanceError(
            f"--freeze-state requires a clean 40-hex git commit (got {git_sha!r}, head={git_head!r})"
        )

    graph = load_factor_graph(root)
    sv = graph.surveys[SURVEY_ID]
    mark = next(iter(graph.radio_marks.values()))
    spec_sha = sha256_file(root / MISSION_SPEC_REL_PATH)
    overlay_sha = sha256_file(root / POINTING_OVERLAY_REL_PATH)
    pipeline_rules = build_default_pipeline_rules()

    census_path = work_dir / "census_hi.json"
    cadence_manifest_sha: str | None = None
    if census_path.is_file():
        census_doc = json.loads(census_path.read_text(encoding="utf-8"))
        cadence_manifest_sha = census_doc.get("cadence_manifest_sha256")

    freeze_body = {
        "schema_version": 1,
        "survey_id": sv.id,
        "code_git_sha": git_sha,
        "spec_sha256": spec_sha,
        "catalog_sha256": sv.catalog_sha256,
        "pointing_overlay_sha256": overlay_sha,
        "signal_class_sha256": mark.signal_class_sha256,
        "cadence_manifest_sha256": cadence_manifest_sha,
        "pipeline_rules": pipeline_rules,
        "eirp_ratio_bins": [list(b) for b in DEFAULT_EIRP_RATIO_BINS],
        "eirp_ratio_inject_values": list(DEFAULT_EIRP_RATIO_INJECT_VALUES),
        "cadences_per_hi_tier": CADENCES_PER_HI_TIER,
        "n_zero_injection_decoys": N_ZERO_INJECTION_DECOYS,
    }
    frozen_sha = hashlib.sha256(
        json.dumps(freeze_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    frozen_doc = {
        **freeze_body,
        "frozen_state_sha256": frozen_sha,
        "frozen_at_utc": now_utc or _utc_now_iso(),
    }
    atomic_write_json(freeze_path, frozen_doc)
    return frozen_doc


# =========================================== Deterministic Drand Manifest
def fetch_and_verify_drand_quicknet(drand_round: int) -> tuple[str, datetime]:
    """Fetch drand quicknet round ``drand_round``, verify its BLS signature, return (hex, dt)."""
    import httpx

    last_err: Exception | None = None
    with httpx.Client(http2=False, follow_redirects=True, timeout=30.0) as client:
        for base in DRAND_ENDPOINTS:
            try:
                resp = client.get(f"{base}/{int(drand_round)}")
                resp.raise_for_status()
                body = resp.json()
                pulse = DrandPulse(
                    round=int(body["round"]),
                    signature=str(body["signature"]),
                    randomness=str(body["randomness"]) if "randomness" in body else None,
                )
                rand_bytes = verify_quicknet_pulse(pulse, expected_round=int(drand_round))
                dt = datetime.fromtimestamp(round_time_unix_s(int(drand_round)), tz=UTC)
                return rand_bytes.hex(), dt
            except (httpx.HTTPError, KeyError, ValueError, WitnessVerificationError) as exc:
                last_err = exc
                continue
    raise WitnessVerificationError(
        f"Failed to fetch and verify drand quicknet round {drand_round}: {last_err}"
    )


def _sha256_u64(seed_material: bytes, tag: str) -> int:
    digest = hashlib.sha256(seed_material + b"|" + tag.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def build_injection_manifest(
    census_doc: Mapping[str, Any],
    *,
    frozen_state_sha256: str,
    drand_round: int,
    drand_randomness_hex: str,
    cadences_per_tier: int = CADENCES_PER_HI_TIER,
    n_decoys: int = N_ZERO_INJECTION_DECOYS,
) -> tuple[list[dict[str, Any]], str]:
    """Deterministically draw 180 stratified cadences (60/HI-tier) + 90 decoys from drand."""
    seed_bytes = f"{frozen_state_sha256}:{drand_round}:{drand_randomness_hex}".encode()
    targets_map: Mapping[str, Mapping[str, Any]] = census_doc["targets"]

    by_tier: dict[str, list[dict[str, Any]]] = {t: [] for t in HI_NOISE_TIERS}
    all_observed: list[dict[str, Any]] = []
    for tname in sorted(targets_map):
        row = targets_map[tname]
        tier = str(row.get("stratum", FIXED_POWER_UNOBSERVED_STRATUM))
        cads = list(row.get("cadences", []))
        if tier not in by_tier or not cads:
            continue
        for c_idx, cad in enumerate(cads):
            item = {
                "target_name": tname,
                "hi_noise_tier": tier,
                "cadence_index": c_idx,
                "cadence": cad,
            }
            by_tier[tier].append(item)
            all_observed.append(item)

    tasks: list[dict[str, Any]] = []
    for tier in HI_NOISE_TIERS:
        pool = by_tier[tier]
        if not pool:
            raise ProvenanceError(
                f"Cannot draw {cadences_per_tier} cadences for HI noise tier {tier!r}: "
                "no observed cadences in census_hi.json"
            )
        ranked = sorted(
            pool,
            key=lambda it: _sha256_u64(
                seed_bytes, f"tier:{tier}:{it['target_name']}:{it['cadence_index']}"
            ),
        )
        for slot in range(cadences_per_tier):
            chosen = ranked[slot % len(ranked)]
            # Deterministic small frequency jitter in [-250, +250] kHz around f_topo.
            u_jitter = (_sha256_u64(seed_bytes, f"jitter:{tier}:{slot}") / float(2**64) - 0.5) * 0.5
            tasks.append(
                {
                    "task_id": f"inj_{tier}_{slot:03d}",
                    "kind": "injection",
                    "hi_noise_tier": tier,
                    "slot": slot,
                    "target_name": chosen["target_name"],
                    "cadence": chosen["cadence"],
                    "freq_jitter_mhz": round(u_jitter, 6),
                }
            )

    if not all_observed:
        raise ProvenanceError("No observed cadences available in census_hi.json for decoy draw")
    ranked_decoys = sorted(
        all_observed,
        key=lambda it: _sha256_u64(seed_bytes, f"decoy:{it['target_name']}:{it['cadence_index']}"),
    )
    for slot in range(n_decoys):
        chosen = ranked_decoys[slot % len(ranked_decoys)]
        tasks.append(
            {
                "task_id": f"decoy_{slot:03d}",
                "kind": "decoy",
                "hi_noise_tier": chosen["hi_noise_tier"],
                "slot": slot,
                "target_name": chosen["target_name"],
                "cadence": chosen["cadence"],
                "freq_jitter_mhz": 0.0,
            }
        )

    manifest_sha = hashlib.sha256(
        json.dumps(tasks, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return tasks, manifest_sha


def _fetch_live_cadence_0000(
    cadence: Mapping[str, Any],
    f_topo_mhz: float,
) -> tuple[list[SubbandData], list[SubbandData]]:
    """Stream single coarse-channel ``0000.h5`` slices for a 6-scan cadence via HTTP Range."""
    import httpx

    on_scans: list[SubbandData] = []
    off_scans: list[SubbandData] = []
    with httpx.Client(http2=False, follow_redirects=True, timeout=60.0) as client:
        for url in cadence["on_urls_0000"]:
            with KeepAliveHTTPRangeFile(url, client=client) as rf:
                on_scans.append(read_hdf5_coarse_channel(rf, f_topo_mhz))
        for url in cadence["off_urls_0000"]:
            with KeepAliveHTTPRangeFile(url, client=client) as rf:
                off_scans.append(read_hdf5_coarse_channel(rf, f_topo_mhz))
    return on_scans, off_scans


def execute_live_campaign(
    root: Path,
    work_dir: Path,
    *,
    drand_round: int,
    out_path: Path,
    workers: int = 4,
    drand_provider: Callable[[int], tuple[str, datetime]] | None = None,
    cadence_fetcher: Callable[
        [Mapping[str, Any], float], tuple[list[SubbandData], list[SubbandData]]
    ]
    | None = None,
    clock_fn: Callable[[], str] | None = None,
    max_tasks_this_run: int | None = None,
    require_clean_git: bool = True,
    data_tier: str = "reproduced_archive",
) -> dict[str, Any] | None:
    """Execute or resume ``--run-live`` with atomic per-cadence checkpointing.

    Returns the sealed ``FixedPowerRecoveryFile`` dict once all tasks complete, or ``None``
    if stopped early via ``max_tasks_this_run`` (used in offline checkpoint/resume tests).
    """
    freeze_path = work_dir / "frozen_state.json"
    census_path = work_dir / "census_hi.json"
    ckpt_path = work_dir / "live_checkpoint.json"
    if not freeze_path.is_file():
        raise ProvenanceError(f"Missing {freeze_path}; run --freeze-state first")
    if not census_path.is_file():
        raise ProvenanceError(f"Missing {census_path}; run --census-hi first")

    frozen_doc = json.loads(freeze_path.read_text(encoding="utf-8"))
    census_doc = json.loads(census_path.read_text(encoding="utf-8"))
    graph = load_factor_graph(root)
    sv = graph.surveys[SURVEY_ID]
    targets = load_targets(sv, graph.root)
    corrections, _, _ = load_pointing_overlay_tables(graph.root)
    target_coords: dict[str, tuple[float, float]] = {}
    for i in range(len(targets)):
        tname = str(targets.names[i])
        if tname in corrections:
            target_coords[tname] = (
                float(corrections[tname]["true_ra_deg"]),
                float(corrections[tname]["true_dec_deg"]),
            )
        else:
            target_coords[tname] = (float(targets.ra_deg[i]), float(targets.dec_deg[i]))

    if require_clean_git:
        git_sha, git_head = git_state(root)
        if git_sha != git_head or git_sha != frozen_doc["code_git_sha"]:
            raise ProvenanceError(
                f"Git state {git_sha!r} (head={git_head!r}) disagrees with frozen_state.json "
                f"{frozen_doc['code_git_sha']!r}"
            )
    else:
        git_sha = str(frozen_doc["code_git_sha"])

    now_fn = clock_fn or _utc_now_iso
    fetch_drand = drand_provider or fetch_and_verify_drand_quicknet
    fetch_cadence = cadence_fetcher or _fetch_live_cadence_0000

    # Load or initialize checkpoint (preserving drand randomness & earliest_injection_utc).
    if ckpt_path.is_file():
        ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        if (
            int(ckpt["drand_round"]) != int(drand_round)
            or ckpt["frozen_state_sha256"] != frozen_doc["frozen_state_sha256"]
        ):
            raise LeakageError(
                "live_checkpoint.json disagrees with frozen_state_sha256 or drand_round"
            )
        drand_rand_hex = str(ckpt["drand_randomness_hex"])
        drand_dt = _parse_utc(str(ckpt["drand_time_utc"]))
        completed: dict[str, dict[str, Any]] = dict(ckpt.get("completed", {}))
    else:
        drand_rand_hex, drand_dt = fetch_drand(int(drand_round))
        completed = {}
        ckpt = {
            "schema_version": 1,
            "frozen_state_sha256": frozen_doc["frozen_state_sha256"],
            "drand_round": int(drand_round),
            "drand_randomness_hex": drand_rand_hex,
            "drand_time_utc": drand_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "completed": completed,
        }

    frozen_dt = _parse_utc(str(frozen_doc["frozen_at_utc"]))
    if not (frozen_dt < drand_dt):
        raise LeakageError(
            f"Unblinded drand round {drand_round}: frozen_at_utc ({frozen_doc['frozen_at_utc']}) "
            f"must strictly precede drand_time ({drand_dt.strftime('%Y-%m-%dT%H:%M:%SZ')})"
        )

    cadences_per_tier = int(frozen_doc.get("cadences_per_hi_tier", CADENCES_PER_HI_TIER))
    n_decoys = int(frozen_doc.get("n_zero_injection_decoys", N_ZERO_INJECTION_DECOYS))
    tasks, manifest_sha = build_injection_manifest(
        census_doc,
        frozen_state_sha256=frozen_doc["frozen_state_sha256"],
        drand_round=int(drand_round),
        drand_randomness_hex=drand_rand_hex,
        cadences_per_tier=cadences_per_tier,
        n_decoys=n_decoys,
    )
    eirp_bins = [tuple(b) for b in frozen_doc.get("eirp_ratio_bins", DEFAULT_EIRP_RATIO_BINS)]
    inject_ratios = [
        float(v)
        for v in frozen_doc.get("eirp_ratio_inject_values", DEFAULT_EIRP_RATIO_INJECT_VALUES)
    ]
    rules = frozen_doc["pipeline_rules"]
    pending = [t for t in tasks if t["task_id"] not in completed]
    if max_tasks_this_run is not None:
        pending = pending[: max(0, int(max_tasks_this_run))]

    lock = threading.Lock()

    def _run_one_task(task: Mapping[str, Any]) -> dict[str, Any]:
        ts_start = now_fn()
        if not (drand_dt < _parse_utc(ts_start)):
            raise LeakageError(
                f"Task {task['task_id']} timestamp {ts_start} does not strictly follow "
                f"drand_time {drand_dt.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            )
        tname = str(task["target_name"])
        ra_deg, dec_deg = target_coords[tname]
        cad = task["cadence"]
        shift = gbt_topocentric_hi_shift(ra_deg, dec_deg, float(cad["mjd_start"]))
        f_topo_mhz = float(shift["topocentric_frequency_mhz"]) + float(
            task.get("freq_jitter_mhz", 0.0)
        )
        drift_topo = float(shift["topocentric_drift_hz_s"])

        on_scans, off_scans = fetch_cadence(cad, f_topo_mhz)
        try:
            if task["kind"] == "decoy":
                res = adjudicate_cadence(
                    on_scans,
                    off_scans,
                    f_topo_mhz=f_topo_mhz,
                    eirp_ratio=0.0,
                    on_snr_threshold=float(rules["snr_threshold"]),
                    off_snr_threshold=float(rules["off_snr_threshold"]),
                    off_veto_window_hz=float(rules["off_veto_window_hz"]),
                    zero_drift_veto_hz_s=float(rules["zero_drift_veto_hz_s"]),
                )
                return {
                    "task_id": task["task_id"],
                    "kind": "decoy",
                    "hi_noise_tier": task["hi_noise_tier"],
                    "injected_at_utc": ts_start,
                    "false_positive": res.false_positive,
                    "n_passing_events": res.n_passing_events,
                }

            bin_outcomes: list[dict[str, Any]] = []
            for b_idx, ratio_val in enumerate(inject_ratios):
                res = adjudicate_cadence(
                    on_scans,
                    off_scans,
                    f_topo_mhz=f_topo_mhz,
                    drift_topo_hz_s=drift_topo,
                    eirp_ratio=ratio_val,
                    on_snr_threshold=float(rules["snr_threshold"]),
                    off_snr_threshold=float(rules["off_snr_threshold"]),
                    off_veto_window_hz=float(rules["off_veto_window_hz"]),
                    zero_drift_veto_hz_s=float(rules["zero_drift_veto_hz_s"]),
                )
                bin_outcomes.append(
                    {
                        "bin_index": b_idx,
                        "eirp_ratio": ratio_val,
                        "recovered": res.recovered,
                        "vetoed_zero_drift": res.vetoed_zero_drift,
                        "hit_on1": res.hit_on1,
                        "passed_on_off": res.passed_on_off,
                    }
                )
            return {
                "task_id": task["task_id"],
                "kind": "injection",
                "hi_noise_tier": task["hi_noise_tier"],
                "injected_at_utc": ts_start,
                "f_topo_mhz": f_topo_mhz,
                "drift_topo_hz_s": drift_topo,
                "bin_outcomes": bin_outcomes,
            }
        finally:
            # Discard raw arrays immediately so peak memory & disk stay bounded.
            del on_scans, off_scans

    def _log_live_progress() -> None:
        n_done = len(completed)
        n_total = len(tasks)
        if n_done % 10 == 0 or n_done == n_total:
            n_inj = sum(1 for r in completed.values() if r["kind"] == "injection")
            n_dec = sum(1 for r in completed.values() if r["kind"] == "decoy")
            print(
                f"[run-live] {n_done}/{n_total} cadences completed (inj={n_inj}, decoys={n_dec})",
                flush=True,
            )

    if pending:
        if int(workers) <= 1:
            for t in pending:
                out = _run_one_task(t)
                completed[out["task_id"]] = out
                ckpt["completed"] = completed
                atomic_write_json(ckpt_path, ckpt)
                _log_live_progress()
        else:
            with ThreadPoolExecutor(max_workers=int(workers)) as pool:
                futs = {pool.submit(_run_one_task, t): t["task_id"] for t in pending}
                for fut in as_completed(futs):
                    out = fut.result()
                    with lock:
                        completed[out["task_id"]] = out
                        ckpt["completed"] = completed
                        atomic_write_json(ckpt_path, ckpt)
                        _log_live_progress()

    if len(completed) < len(tasks):
        return None

    # Aggregate all completed tasks deterministically in manifest order.
    earliest_utc = min(str(completed[t["task_id"]]["injected_at_utc"]) for t in tasks)
    latest_utc = max(str(completed[t["task_id"]]["injected_at_utc"]) for t in tasks)
    if not (frozen_dt < drand_dt < _parse_utc(earliest_utc)):
        raise LeakageError(
            f"Blinding order violated: frozen={frozen_doc['frozen_at_utc']}, "
            f"drand={drand_dt.strftime('%Y-%m-%dT%H:%M:%SZ')}, earliest_inj={earliest_utc}"
        )

    strata: list[dict[str, Any]] = []
    for tier in HI_NOISE_TIERS:
        tier_tasks = [
            completed[t["task_id"]]
            for t in tasks
            if t["kind"] == "injection" and t["hi_noise_tier"] == tier
        ]
        for b_idx, (b_lo, b_hi) in enumerate(eirp_bins):
            n_inj = len(tier_tasks)
            n_rec = sum(1 for r in tier_tasks if r["bin_outcomes"][b_idx]["recovered"])
            n_zd = sum(1 for r in tier_tasks if r["bin_outcomes"][b_idx]["vetoed_zero_drift"])
            n_on1 = sum(1 for r in tier_tasks if r["bin_outcomes"][b_idx]["hit_on1"])
            n_onoff = sum(1 for r in tier_tasks if r["bin_outcomes"][b_idx]["passed_on_off"])
            pt = n_rec / n_inj
            cp_lo, cp_hi = hephaistos.clopper_pearson(n_rec, n_inj, cl=0.95)
            strata.append(
                {
                    "stratum_id": f"{tier}_bin{b_idx}",
                    "eirp_ratio_bin_lo": float(b_lo),
                    "eirp_ratio_bin_hi": float(b_hi),
                    "hi_noise_tier": tier,
                    "n_injected": n_inj,
                    "n_recovered": n_rec,
                    "n_vetoed_zero_drift": n_zd,
                    "n_hit_on1": n_on1,
                    "n_passed_on_off": n_onoff,
                    "recovery_point": pt,
                    "clopper_pearson_95_lo": cp_lo,
                    "clopper_pearson_95_hi": cp_hi,
                }
            )

    decoy_rows = [completed[t["task_id"]] for t in tasks if t["kind"] == "decoy"]
    n_dec = len(decoy_rows)
    n_fp = sum(1 for r in decoy_rows if r["false_positive"])
    fp_lo, fp_hi = hephaistos.clopper_pearson(n_fp, n_dec, cl=0.95)

    census_win = census_doc.get("archive_query_window_utc")
    q_start = str(census_win[0]) if census_win else earliest_utc
    q_end = max(str(census_win[1]) if census_win else latest_utc, latest_utc)

    doc: dict[str, Any] = {
        "schema_version": 1,
        "survey_id": sv.id,
        "catalog_sha256": sv.catalog_sha256,
        "data_tier": data_tier,
        "code_git_sha": git_sha,
        "signal_class_sha256": frozen_doc["signal_class_sha256"],
        "frozen_state_sha256": frozen_doc["frozen_state_sha256"],
        "frozen_at_utc": frozen_doc["frozen_at_utc"],
        "earliest_injection_utc": earliest_utc,
        "drand_round": int(drand_round),
        "drand_randomness_hex": drand_rand_hex,
        "injection_manifest_sha256": manifest_sha,
        "archive_query_window_utc": [q_start, q_end],
        "cadence_manifest_sha256": census_doc.get("cadence_manifest_sha256"),
        "pointing_header_audit": census_doc.get("pointing_header_audit"),
        "pipeline_rules": rules,
        "off_axis_recovery_verified": False,
        "zero_injection_decoys": {
            "n_decoys": n_dec,
            "n_false_positives": n_fp,
            "false_positive_rate": n_fp / n_dec if n_dec else 0.0,
            "clopper_pearson_95": [fp_lo, fp_hi],
        },
        "strata": strata,
        "target_stratum": list(census_doc["target_stratum"]),
    }
    sealed = seal_fixed_power_recovery(doc)
    raw = fixed_power_recovery_bytes(sealed)
    atomic_write_bytes(out_path, raw)
    # Verify the written file end-to-end offline before returning.
    load_fixed_power_recovery_file(
        out_path, sv, require_reproduced_archive=(data_tier == "reproduced_archive")
    )
    return sealed


# ============================================== Offline Dry-Run & Promotion
def build_dry_run_artifact(
    root: Path | None = None,
    *,
    seed: int = 42,
    drand_round: int = 35_000_000,
    off_axis_recovery_verified: bool = False,
) -> dict[str, Any]:
    """Build a deterministic ``synthetic_proxy`` ``FixedPowerRecoveryFile`` offline."""
    graph = load_factor_graph(root)
    sv = graph.surveys[SURVEY_ID]
    targets = load_targets(sv, graph.root)
    mark = next(iter(graph.radio_marks.values()))
    git_sha, _ = git_state(graph.root)
    rng = np.random.default_rng(np.random.SeedSequence(seed))

    target_tiers = assign_hi_noise_tiers(targets.ra_deg, targets.dec_deg)
    drand_rand = hashlib.sha256(f"synthetic-drand:{drand_round}:{seed}".encode()).hexdigest()

    # Deterministic synthetic recovery curve: lower recovery near threshold and in bright HI.
    tier_penalty = {"quiet_off_plane": 0.0, "moderate_hi": 0.05, "bright_hi_plane": 0.14}
    bin_base = {0: 0.0, 1: 0.58, 2: 0.84, 3: 0.94, 4: 0.98}
    strata: list[dict[str, Any]] = []
    for tier_name in HI_NOISE_TIERS:
        pen = tier_penalty[tier_name]
        for b_idx, (b_lo, b_hi) in enumerate(DEFAULT_EIRP_RATIO_BINS):
            n_inj = 60
            p_true = max(0.0, min(1.0, bin_base[b_idx] - (pen if b_idx > 0 else 0.0)))
            n_rec = int(rng.binomial(n_inj, p_true)) if p_true > 0.0 else 0
            n_onoff = min(n_inj, n_rec + (1 if n_rec < n_inj and b_idx > 0 else 0))
            n_on1 = min(n_inj, n_onoff + (1 if n_onoff < n_inj and b_idx > 0 else 0))
            pt = n_rec / n_inj
            cp_lo, cp_hi = hephaistos.clopper_pearson(n_rec, n_inj, cl=0.95)
            row: dict[str, Any] = {
                "stratum_id": f"{tier_name}_bin{b_idx}",
                "eirp_ratio_bin_lo": b_lo,
                "eirp_ratio_bin_hi": b_hi,
                "hi_noise_tier": tier_name,
                "n_injected": n_inj,
                "n_recovered": n_rec,
                "n_vetoed_zero_drift": 0,
                "n_hit_on1": n_on1,
                "n_passed_on_off": n_onoff,
                "recovery_point": pt,
                "clopper_pearson_95_lo": cp_lo,
                "clopper_pearson_95_hi": cp_hi,
            }
            if off_axis_recovery_verified:
                row["off_axis_theta_arcmin_range"] = [0.0, 4.2]
            strata.append(row)

    n_decoys = 90
    n_fp = 0
    fp_cp_lo, fp_cp_hi = hephaistos.clopper_pearson(n_fp, n_decoys, cl=0.95)
    frozen_dt = datetime(2026, 12, 29, 0, 0, 0, tzinfo=UTC)
    earliest_dt = frozen_dt + timedelta(hours=1)
    pipeline_rules = build_default_pipeline_rules(channelization_hz=VEGAS_FINE_CHANNEL_HZ)
    if sv.radio_sensitivity and sv.radio_sensitivity.drift_rate_range_hz_s is not None:
        pipeline_rules["drift_rate_range_hz_s"] = list(sv.radio_sensitivity.drift_rate_range_hz_s)
    frozen_state_sha = hashlib.sha256(
        json.dumps(pipeline_rules, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    manifest_sha = hashlib.sha256(
        f"bl692-manifest:{drand_round}:{drand_rand}:{len(target_tiers)}".encode()
    ).hexdigest()

    doc: dict[str, Any] = {
        "schema_version": 1,
        "survey_id": sv.id,
        "catalog_sha256": sv.catalog_sha256,
        "data_tier": "synthetic_proxy",
        "code_git_sha": git_sha,
        "signal_class_sha256": mark.signal_class_sha256,
        "frozen_state_sha256": frozen_state_sha,
        "frozen_at_utc": frozen_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "earliest_injection_utc": earliest_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "drand_round": drand_round,
        "drand_randomness_hex": drand_rand,
        "injection_manifest_sha256": manifest_sha,
        "pipeline_rules": pipeline_rules,
        "off_axis_recovery_verified": off_axis_recovery_verified,
        "zero_injection_decoys": {
            "n_decoys": n_decoys,
            "n_false_positives": n_fp,
            "false_positive_rate": n_fp / n_decoys,
            "clopper_pearson_95": [fp_cp_lo, fp_cp_hi],
        },
        "strata": strata,
        "target_stratum": target_tiers,
    }
    return seal_fixed_power_recovery(doc)


def promote_candidate(
    candidate_path: Path,
    dest_path: Path,
    *,
    root: Path | None = None,
) -> tuple[str, str]:
    """Verify and promote a blinded ``reproduced_archive`` recovery candidate.

    Refuses promotion unless ``data_tier == 'reproduced_archive'``, clean git SHA,
    ``< 5 MB``, valid ``content_sha256``, ``frozen_at_utc < earliest_injection_utc``,
    ``n_observed >= 600``, and full offline Clopper-Pearson / decoy recomputation pass.
    """
    graph = load_factor_graph(root)
    sv = graph.surveys[SURVEY_ID]
    res = load_fixed_power_recovery_file(
        candidate_path,
        sv,
        require_reproduced_archive=True,
    )
    if res.record.data_tier != "reproduced_archive":
        raise ProvenanceError("only reproduced_archive recovery artifacts may be promoted")
    if not res.recovery_model.frozen_before_injections:
        raise LeakageError("cannot promote unblinded recovery artifact")
    raw = candidate_path.read_bytes()
    atomic_write_bytes(dest_path, raw)
    return res.file_sha256, res.detail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=("BL-692 fixed-power cadence injection-recovery audit runner (v0.4.0b-prep2).")
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Offline deterministic rehearsal emitting a synthetic_proxy recovery artifact.",
    )
    mode.add_argument(
        "--verify-artifact",
        type=Path,
        help="Offline verify an existing FixedPowerRecoveryFile JSON.",
    )
    mode.add_argument(
        "--promote-from",
        type=Path,
        help="Verify and promote a reproduced_archive candidate recovery artifact.",
    )
    mode.add_argument(
        "--census-hi",
        action="store_true",
        help="Live archival HI-line noise census on 0002.h5 across all 692 locked targets.",
    )
    mode.add_argument(
        "--freeze-state",
        action="store_true",
        help="Verify clean commit SHA and freeze spec + catalog + pipeline rules into work-dir.",
    )
    mode.add_argument(
        "--run-live",
        action="store_true",
        help="Stream 0000.h5 cadences from post-freeze drand round and seal candidate JSON.",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=DEFAULT_WORK_DIR,
        help=f"External checkpoint/resume directory (default: {DEFAULT_WORK_DIR}).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="ThreadPoolExecutor worker count for --census-hi / --run-live (default: 4).",
    )
    parser.add_argument(
        "--drand-round",
        type=int,
        default=None,
        help="Post-freeze drand quicknet round number (required for --run-live).",
    )
    parser.add_argument(
        "--out", type=Path, default=None, help="Output JSON path (--dry-run or --run-live)."
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=None,
        help=f"Destination path for --promote-from (default: {FIXED_POWER_RECOVERY_PATH}).",
    )
    parser.add_argument(
        "--seed", type=int, default=42, help="Deterministic RNG seed for --dry-run (default: 42)."
    )
    parser.add_argument("--root", type=Path, default=None, help="Repository root.")
    args = parser.parse_args(argv)

    root = find_project_root(args.root)
    graph = load_factor_graph(root)
    sv = graph.surveys[SURVEY_ID]

    if args.dry_run:
        doc = build_dry_run_artifact(root, seed=args.seed)
        raw = fixed_power_recovery_bytes(doc)
        if args.out is not None:
            out_path = args.out
            atomic_write_bytes(out_path, raw)
            res = load_fixed_power_recovery_file(out_path, sv, require_reproduced_archive=False)
        else:
            with tempfile.TemporaryDirectory(prefix="bl692_recovery_dry_run_") as td:
                out_path = Path(td) / "bl692_fixed_power_recovery.dry_run.json"
                out_path.write_bytes(raw)
                res = load_fixed_power_recovery_file(out_path, sv, require_reproduced_archive=False)
        print(
            f"DRY-RUN OK | data_tier={res.record.data_tier} | sha256={res.file_sha256} | "
            f"bytes={res.n_bytes} | {res.detail}"
        )
        return 0

    if args.verify_artifact is not None:
        res = load_fixed_power_recovery_file(
            args.verify_artifact, sv, require_reproduced_archive=False
        )
        print(
            f"VERIFY OK | data_tier={res.record.data_tier} | sha256={res.file_sha256} | "
            f"bytes={res.n_bytes} | {res.detail}"
        )
        return 0

    if args.promote_from is not None:
        dest = args.dest if args.dest is not None else (root / FIXED_POWER_RECOVERY_PATH)
        sha, detail = promote_candidate(args.promote_from, dest, root=root)
        print(f"PROMOTED OK | dest={dest} | sha256={sha} | {detail}")
        return 0

    if args.census_hi:
        census_path = run_census_hi(root, args.work_dir, workers=args.workers)
        print(f"CENSUS-HI OK | path={census_path}")
        return 0

    if args.freeze_state:
        frozen = run_freeze_state(root, args.work_dir)
        print(
            f"FREEZE-STATE OK | frozen_state_sha256={frozen['frozen_state_sha256']} | "
            f"frozen_at_utc={frozen['frozen_at_utc']} | code_git_sha={frozen['code_git_sha']}"
        )
        return 0

    if args.run_live:
        if args.drand_round is None or args.out is None:
            parser.error("--run-live requires both --drand-round <R> and --out <candidate.json>")
        sealed = execute_live_campaign(
            root,
            args.work_dir,
            drand_round=args.drand_round,
            out_path=args.out,
            workers=args.workers,
        )
        assert sealed is not None
        print(
            f"RUN-LIVE OK | out={args.out} | content_sha256={sealed['content_sha256']} | "
            f"drand_round={args.drand_round}"
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
