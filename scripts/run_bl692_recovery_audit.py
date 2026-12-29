"""Opt-in cadence injection-recovery audit runner for ``bl692_fixed_power_recovery_audit``.

``v0.4.0b-prep`` (100% offline):

* ``--dry-run``: builds a deterministic ``synthetic_proxy`` ``FixedPowerRecoveryFile``
  covering all 692 locked Breakthrough Listen primaries (stratified by Galactic-latitude HI
  noise tier and EIRP-ratio bin, with exact 95% Clopper-Pearson intervals, zero-injection
  decoys, and a post-freeze synthetic drand manifest digest), writes it to ``--out`` (or a
  temporary directory), and verifies it end-to-end through
  ``registry.load_fixed_power_recovery_file``.
* ``--verify-artifact <path>``: runs full offline schema, digest, Clopper-Pearson, and
  decoy re-verification on any candidate recovery JSON.
* ``--promote-from <candidate>``: refuses promotion unless the candidate carries
  ``data_tier == 'reproduced_archive'``, a clean 40/64-hex ``code_git_sha``, size strictly
  below 5 MB, matching ``content_sha256``, strict blinding
  (``frozen_at_utc < earliest_injection_utc``), and full offline re-derivation.

Includes ``gbt_topocentric_hi_shift``: a pure 100%-offline Astropy helper (built-in solar
system ephemeris, zero IERS downloads) computing the topocentric frequency and topocentric
drift rate of a ``1420.405752 MHz`` SSB beacon at GBT and checking both ``[-2.0, 2.0] Hz/s``
and the pipeline's zero-drift veto.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import astropy.units as u
import numpy as np
from astropy.coordinates import EarthLocation, SkyCoord, solar_system_ephemeris
from astropy.time import Time

from fermi_desk.errors import LeakageError, ProvenanceError
from fermi_desk.inference.engine import git_state
from fermi_desk.models import hephaistos
from fermi_desk.registry import (
    find_project_root,
    fixed_power_recovery_bytes,
    load_factor_graph,
    load_fixed_power_recovery_file,
    load_targets,
    seal_fixed_power_recovery,
)
from fermi_desk.schemas import FIXED_POWER_RECOVERY_PATH

SURVEY_ID = "bl_enriquez_2017_692"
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
HI_NOISE_TIERS: tuple[str, ...] = ("quiet_off_plane", "moderate_hi", "bright_hi_plane")


def gbt_topocentric_hi_shift(
    ra_deg: float,
    dec_deg: float,
    mjd: float,
    rest_freq_mhz: float = HI_REST_FREQUENCY_MHZ,
    intrinsic_drift_hz_s: float = 0.0,
    *,
    dt_s: float = 300.0,
    drift_range_hz_s: tuple[float, float] = (-2.0, 2.0),
    zero_drift_veto_hz_s: float = 0.01,
) -> dict:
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
        "clears_zero_drift_veto": bool(abs(total_drift) > zero_drift_veto_hz_s),
        "drift_range_hz_s": [float(d_lo), float(d_hi)],
        "zero_drift_veto_hz_s": float(zero_drift_veto_hz_s),
    }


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


def build_dry_run_artifact(
    root: Path | None = None,
    *,
    seed: int = 42,
    drand_round: int = 35_000_000,
    off_axis_recovery_verified: bool = False,
) -> dict:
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
    strata: list[dict] = []
    for tier_name in HI_NOISE_TIERS:
        pen = tier_penalty[tier_name]
        for b_idx, (b_lo, b_hi) in enumerate(DEFAULT_EIRP_RATIO_BINS):
            n_inj = 60
            p_true = max(0.0, min(1.0, bin_base[b_idx] - (pen if b_idx > 0 else 0.0)))
            n_rec = int(rng.binomial(n_inj, p_true)) if p_true > 0.0 else 0
            pt = n_rec / n_inj
            cp_lo, cp_hi = hephaistos.clopper_pearson(n_rec, n_inj, cl=0.95)
            row: dict = {
                "stratum_id": f"{tier_name}_bin{b_idx}",
                "eirp_ratio_bin_lo": b_lo,
                "eirp_ratio_bin_hi": b_hi,
                "hi_noise_tier": tier_name,
                "n_injected": n_inj,
                "n_recovered": n_rec,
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
    drift_range = (
        list(sv.radio_sensitivity.drift_rate_range_hz_s)
        if sv.radio_sensitivity and sv.radio_sensitivity.drift_rate_range_hz_s is not None
        else [-2.0, 2.0]
    )
    pipeline_rules = {
        "channelization_hz": float(sv.radio_sensitivity.channel_bandwidth_hz)
        if sv.radio_sensitivity
        else 3.0,
        "drift_rate_range_hz_s": drift_range,
        "snr_threshold": float(sv.radio_sensitivity.snr_threshold)
        if sv.radio_sensitivity
        else 25.0,
        "rfi_mask_spec": "GBT L-band persistent notch + per-cadence birdie mask (dry-run)",
        "on_off_veto": "ABACAD 6-pointing ON/OFF spatial filter",
        "zero_drift_veto_checked": True,
        "topocentric_hi_shift_applied": True,
        "zero_drift_veto_hz_s": 0.01,
    }
    frozen_state_sha = hashlib.sha256(
        json.dumps(pipeline_rules, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    manifest_sha = hashlib.sha256(
        f"bl692-manifest:{drand_round}:{drand_rand}:{len(target_tiers)}".encode()
    ).hexdigest()

    doc = {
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
    and full offline Clopper-Pearson / decoy recomputation pass.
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
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(raw)
    return res.file_sha256, res.detail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="BL-692 fixed-power cadence injection-recovery audit runner (v0.4.0b-prep)."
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
    parser.add_argument("--out", type=Path, default=None, help="Output path for --dry-run.")
    parser.add_argument(
        "--dest",
        type=Path,
        default=None,
        help=f"Destination path for --promote-from (default: {FIXED_POWER_RECOVERY_PATH}).",
    )
    parser.add_argument(
        "--seed", type=int, default=42, help="Deterministic RNG seed (default: 42)."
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
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(raw)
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

    dest = args.dest if args.dest is not None else (root / FIXED_POWER_RECOVERY_PATH)
    sha, detail = promote_candidate(args.promote_from, dest, root=root)
    print(f"PROMOTED OK | dest={dest} | sha256={sha} | {detail}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
