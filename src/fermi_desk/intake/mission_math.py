"""Pure mission arithmetic shared by the queue runners and the Data-Lane validator
(v0.3.0c; docs/V0_3_SPEC.md Section 7, SPEC.md Section 4.6).

Standard library only: no NumPy, no engine, no file or network I/O. The same functions
build a result (``fermi-desk queue run`` / ``fermi-desk submit``) and re-derive it from a
submitted document (``fermi-desk validate --artifact-only``), so a recorded summary can
never drift from the rule that defines it.

Two missions are covered:

- the Tier-0 prior-sensitivity grid (``ComputeGridSpec`` / ``SensitivityGridResult``):
  queue parameters, the frozen decision rule, the control counts and the output digest;
- the Tier-1 W3 image-centroid screen (``ImageCentroidProtocol`` / ``W3CentroidBlock``):
  great-circle offsets, the k-sigma screen at the locked floor, exact Clopper-Pearson
  intervals and the frozen interval-overlap decision rule.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from fermi_desk.intake.sampler import frame_fields

VALID_FINITE_GALAXY = "valid_finite_galaxy"
GRID_NULL = "qualified_null"
GRID_FAILED_SCREEN = "qualified_failed_screen"
NOT_EVALUABLE = "not_evaluable"
HEADLINE_SUM_TOLERANCE = 1e-9  # |headline - (earth_unreached + radio)|, log10 units
OFFSET_TOLERANCE_ARCSEC = 1e-6
INTERVAL_TOLERANCE = 1e-9
FWHM_PER_SIGMA = 2.0 * math.sqrt(2.0 * math.log(2.0))  # 2.3548...
CANDIDATE_ORDER_TAG = b"fermi-desk/v0.3/p0/candidate-order"
_CP_ALPHA = 0.05
_CP_ITERATIONS = 200


# ================================================================ Tier-0 compute grid
def grid_job_parameters(grid: Mapping[str, Any], pair: Sequence[str]) -> dict:
    """Queue parameters of a compute-grid job, derived from its frozen ``compute_grid``.

    ``grid`` is ``ComputeGridSpec.model_dump(mode="json")``; ``pair`` is
    ``(hypothesis_id, competing_hypothesis_id)``. The mission spec is the single source of
    these parameters: the queue never carries its own copy.
    """
    engine = grid["engine"]
    return {
        "runner": grid["runner"],
        "pair": list(pair),
        "geometry": engine["geometry"],
        "radio_mode": engine["radio_mode"],
        "headline_policy": engine["headline_policy"],
        "marginalize_lookback": engine["marginalize_lookback"],
        "n_quad": engine["n_quad"],
        "n_mc": engine["n_mc"],
        "n_importance": engine["n_importance"],
        "channels": list(engine["channels"]),
        "seed": engine["seed"],
        "cells": [
            {
                "cell_id": cell["cell_id"],
                "axis": cell["axis"],
                "galactic_disk_radius_kpc": cell["galactic_disk_radius_kpc"],
                "disk_profile": cell["disk_profile"],
                "lookback_prior_bounds_gyr": list(cell["lookback_prior_bounds_gyr"]),
            }
            for cell in grid["cells"]
        ],
        "decision_rule": {
            "statistic": grid["decision_rule"]["statistic"],
            "threshold": grid["decision_rule"]["threshold"],
            "null_when": grid["decision_rule"]["null_when"],
        },
    }


def grid_engine_from_parameters(parameters: Mapping[str, Any]) -> dict:
    """The ``GridEngineSpec`` document that a set of queue parameters was run with."""
    return {
        "geometry": parameters["geometry"],
        "radio_mode": parameters["radio_mode"],
        "headline_policy": parameters["headline_policy"],
        "marginalize_lookback": parameters["marginalize_lookback"],
        "seed": parameters["seed"],
        "n_quad": parameters["n_quad"],
        "n_mc": parameters["n_mc"],
        "n_importance": parameters["n_importance"],
        "channels": list(parameters["channels"]),
    }


def _finite(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def cell_is_usable(cell: Mapping[str, Any]) -> bool:
    """A cell enters the statistic when all three quantities are finite and the finite
    Galaxy geometry reported ``valid_finite_galaxy`` for both hypotheses."""
    return (
        all(_finite(cell.get(key)) for key in ("earth_unreached", "radio", "headline_log10_bf"))
        and cell.get("local_approx_status") == VALID_FINITE_GALAXY
    )


def grid_statistic(cells: Sequence[Mapping[str, Any]]) -> float | None:
    """``max |headline_log10_bf|`` over the usable cells; ``None`` if any cell is unusable."""
    if not cells or not all(cell_is_usable(cell) for cell in cells):
        return None
    return max(abs(float(cell["headline_log10_bf"])) for cell in cells)


def grid_decision(statistic: float | None, threshold: float) -> str:
    """The frozen rule: a null iff the statistic is strictly below the threshold."""
    if statistic is None:
        return NOT_EVALUABLE
    return GRID_NULL if statistic < threshold else GRID_FAILED_SCREEN


def grid_control_summary(cells: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Control counts of a grid, from its cells alone.

    A cell is *masked* when it is unusable. The recovery controls are the operator's
    independent re-executions: one is *injected* per cell that carries a
    ``replay_results_sha256`` and *recovered* when that digest equals ``results_sha256``.
    ``n_effective`` counts the usable cells whose replay reproduced them.
    """
    usable = [cell_is_usable(cell) for cell in cells]
    replayed = [cell.get("replay_results_sha256") is not None for cell in cells]
    matched = [
        done and cell["replay_results_sha256"] == cell["results_sha256"]
        for cell, done in zip(cells, replayed, strict=True)
    ]
    return {
        "n_total": len(cells),
        "n_masked": len(cells) - sum(usable),
        "n_unmasked": sum(usable),
        "n_effective": sum(ok and hit for ok, hit in zip(usable, matched, strict=True)),
        "n_controls_injected": sum(replayed),
        "n_controls_recovered": sum(matched),
    }


def strip_replay(results: Mapping[str, Any]) -> dict:
    """A grid result without its replay digests: exactly what one execution produced."""
    return {
        **results,
        "cells": [
            {k: v for k, v in cell.items() if k != "replay_results_sha256"}
            for cell in results["cells"]
        ],
    }


def canonical_sha256(obj: object) -> str:
    """The queue's output digest: SHA-256 of ``json.dumps(obj, sort_keys=True)``.

    Identical to ``fermi_desk.inference.engine.canonical_sha256``; restated here so the
    validator can recompute an output digest without importing the engine.
    """
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=True).encode()).hexdigest()


def grid_output_sha256(
    job_id: str, parameters: Mapping[str, Any], rng_seed: int, results: Mapping[str, Any]
) -> str:
    """``output_sha256`` of a grid run: the digest ``fermi-desk queue run`` records.

    Hashes ``{job_id, parameters, rng_seed, results}`` with ``results`` stripped of replay
    digests, so a run and its replay produce the same value.
    """
    return canonical_sha256(
        {
            "job_id": job_id,
            "parameters": dict(parameters),
            "rng_seed": rng_seed,
            "results": strip_replay(results),
        }
    )


# ====================================================== Tier-1 W3 image-centroid screen
def separation_arcsec(ra1_deg: float, dec1_deg: float, ra2_deg: float, dec2_deg: float) -> float:
    """Great-circle separation in arcseconds (Vincenty formula, as ``SkyCoord.separation``)."""
    lon1, lat1, lon2, lat2 = (math.radians(v) for v in (ra1_deg, dec1_deg, ra2_deg, dec2_deg))
    sdlon, cdlon = math.sin(lon2 - lon1), math.cos(lon2 - lon1)
    slat1, slat2, clat1, clat2 = math.sin(lat1), math.sin(lat2), math.cos(lat1), math.cos(lat2)
    num1 = clat2 * sdlon
    num2 = clat1 * slat2 - slat1 * clat2 * cdlon
    denominator = slat1 * slat2 + clat1 * clat2 * cdlon
    return math.degrees(math.atan2(math.hypot(num1, num2), denominator)) * 3600.0


def level_false_alarm(k_sigma: int, three_sigma_false_alarm: float) -> float:
    """Nominal false-alarm probability of the ``k``-sigma screen (the Gate #1 convention).

    ``k = 3`` is the frozen constant of the protocol; 4 and 5 sigma use the two-sided
    Gaussian tail ``2 (1 - Phi(k)) = erfc(k / sqrt(2))``.
    """
    if k_sigma == 3:
        return three_sigma_false_alarm
    if k_sigma not in (4, 5):
        raise ValueError(f"unsupported sigma level {k_sigma!r}")
    return math.erfc(k_sigma / math.sqrt(2.0))


def level_threshold(k_sigma: int, three_sigma_false_alarm: float) -> float:
    """Normalized offset ``r / sigma_tot`` above which the ``k``-sigma screen flags a star."""
    return math.sqrt(-2.0 * math.log(level_false_alarm(k_sigma, three_sigma_false_alarm)))


def normalized_offset(
    offset_arcsec: float, w3snr: float, *, w3_fwhm_arcsec: float, floor_arcsec: float
) -> float:
    """``r / sqrt(sigma_stat^2 + sigma_sys^2)`` with ``sigma_stat = FWHM / (2.355 SNR)``."""
    sigma_stat = w3_fwhm_arcsec / (FWHM_PER_SIGMA * w3snr)
    return offset_arcsec / math.hypot(sigma_stat, floor_arcsec)


def _binomial_cdf(k: int, n: int, p: float) -> float:
    """``P(X <= k)`` for ``X ~ Binomial(n, p)``, by exact summation."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    q = 1.0 - p
    return math.fsum(math.comb(n, i) * p**i * q ** (n - i) for i in range(k + 1))


def _bisect(fn, target: float, *, increasing: bool) -> float:
    lo, hi = 0.0, 1.0
    for _ in range(_CP_ITERATIONS):
        mid = (lo + hi) / 2.0
        if (fn(mid) < target) == increasing:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def clopper_pearson_95(k: int, n: int) -> tuple[float, float]:
    """Exact two-sided 95% Clopper-Pearson interval of ``k`` successes in ``n`` trials.

    Lower bound: ``p`` with ``P(X >= k | p) = 0.025`` (0 when ``k = 0``); upper bound:
    ``p`` with ``P(X <= k | p) = 0.025`` (1 when ``k = n``). Solved by bisection on the
    exact binomial sum; ``n = 0`` gives the uninformative ``(0, 1)``.
    """
    if type(k) is not int or type(n) is not int or not 0 <= k <= n:
        raise ValueError("clopper_pearson_95 needs integers with 0 <= k <= n")
    if n == 0:
        return 0.0, 1.0
    half = _CP_ALPHA / 2.0
    lower = (
        0.0
        if k == 0
        else _bisect(lambda p: 1.0 - _binomial_cdf(k - 1, n, p), half, increasing=True)
    )
    upper = 1.0 if k == n else _bisect(lambda p: _binomial_cdf(k, n, p), half, increasing=False)
    return lower, upper


def rate_interval(k: int, n: int) -> dict:
    lower, upper = clopper_pearson_95(k, n)
    return {"n_flagged": k, "n_stars": n, "clopper_pearson_95": [lower, upper]}


def w3_decision(measured: Mapping[str, Any], baseline: Mapping[str, Any]) -> str:
    """The frozen interval rule at 3 sigma.

    ``qualified_failed_screen`` iff the lower 95% bound of the measured rate lies strictly
    above the upper 95% bound of the locked baseline rate (the screen's false-alarm rate is
    significantly higher than where the floor was established); ``qualified_null``
    otherwise. With no measured star the rule cannot be evaluated.
    """
    if measured["n_stars"] == 0:
        return NOT_EVALUABLE
    if measured["clopper_pearson_95"][0] > baseline["clopper_pearson_95"][1]:
        return GRID_FAILED_SCREEN
    return GRID_NULL


def w3_summary(
    stars: Sequence[Mapping[str, Any]],
    *,
    floor_arcsec: float,
    w3_fwhm_arcsec: float,
    three_sigma_false_alarm: float,
    baseline_flagged: int,
    baseline_stars: int,
) -> dict:
    """Counts, exact intervals and the decision of an image-centroid submission.

    The primary rows count measured stars only. ``conservative_three_sigma`` also counts
    every star whose centroid left the cutout as flagged (the v0.2.3 convention); it is
    reported beside the primary row and does not enter the decision.
    """
    measured = [star for star in stars if star["status"] == "measured"]
    diverged = sum(star["status"] == "centroid_diverged" for star in stars)
    z = [
        normalized_offset(
            star["offset_arcsec"],
            star["w3snr"],
            w3_fwhm_arcsec=w3_fwhm_arcsec,
            floor_arcsec=floor_arcsec,
        )
        for star in measured
    ]
    screens = {
        str(k): rate_interval(
            sum(value > level_threshold(k, three_sigma_false_alarm) for value in z),
            len(measured),
        )
        for k in (3, 4, 5)
    }
    baseline = rate_interval(baseline_flagged, baseline_stars)
    return {
        "n_selected": len(stars),
        "n_measured": len(measured),
        "n_centroid_diverged": diverged,
        "n_unusable_cutout": sum(star["status"] == "unusable_cutout" for star in stars),
        "screens": screens,
        "conservative_three_sigma": rate_interval(
            screens["3"]["n_flagged"] + diverged, len(measured) + diverged
        ),
        "baseline_three_sigma": baseline,
        "decision": w3_decision(screens["3"], baseline),
    }


def w3_control_summary(stars: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Control counts of an image-centroid submission, from its stars alone.

    A star is *masked* when its cutout was unusable. Every measured star carries one
    synthetic injection-recovery control. ``n_effective`` is the number of measured stars.
    """
    measured = [star for star in stars if star["status"] == "measured"]
    unusable = sum(star["status"] == "unusable_cutout" for star in stars)
    return {
        "n_total": len(stars),
        "n_masked": unusable,
        "n_unmasked": len(stars) - unusable,
        "n_effective": len(measured),
        "n_controls_injected": len(measured),
        "n_controls_recovered": sum(star["injection_recovered"] is True for star in measured),
    }


def candidate_order_key(derived_seed: bytes, cone_id: str, source_id: str) -> str:
    """Order key of one candidate star within its cone (lower-case hex; ascending order).

    ``SHA-256(frame(tag, derived_seed, cone_id, source_id))`` with the 32-byte seed of the
    witnessed assignment. The order is unpredictable before the drand round and fixed
    after it, so the per-cone cap cannot be used to pick favourable stars.
    """
    if type(derived_seed) is not bytes or len(derived_seed) != 32:
        raise ValueError("derived_seed must be exactly 32 raw bytes")
    return hashlib.sha256(
        frame_fields(
            [CANDIDATE_ORDER_TAG, derived_seed, cone_id.encode("ascii"), source_id.encode("ascii")]
        )
    ).hexdigest()


def close_enough(a: float | None, b: float | None, tolerance: float) -> bool:
    """Both ``None``, or both numbers within ``tolerance``."""
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(a, b, rel_tol=0.0, abs_tol=tolerance)
