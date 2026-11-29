"""Large-N W3 centroid false-alarm campaign under the frozen Gate #1 floor (v0.2.3).

Tier-1 archival job ``wise_independent_control_fields``. Gate #1 (Milestone 2.5) fitted the
W3 centroid registration floor ``sigma_sys`` on 77 calibration stars and saw 0/77 withheld
3-sigma false alarms: a 95% Clopper-Pearson upper bound of 4.68%, with a 2/77 in-sample tail
on the calibration half. This module evaluates a much larger, **strictly withheld** control
sample against that frozen floor. Nothing measured here is ever used as a threshold.

Measurement (identical to Gate #1, ``scripts/run_wise_control_experiment.py``): the
Gaussian-windowed W3 centroid on a 60 arcsec AllWISE Atlas W3 cutout, compared with the Gaia
DR3 position propagated to the AllWISE mean epoch; per-axis statistical scale
``sigma_stat = FWHM / (2.355 SNR_W3)`` (Ren et al. 2026 eq. 1). The AllWISE *catalog*
position is recorded beside it but is not the statistic: it is a multi-band profile-fit
position dominated by W1/W2 and is ~14x tighter than the W3 image centroid on the locked
Gate #1 stars, so testing it against a W3 floor would return zero false alarms by
construction.

Contents (all pure: no file or network I/O, explicit seeds, angles as astropy Quantities):

* seeded patch layout disjoint from the Gate #1 and unWISE cones, and its independent audit;
* the Gaia DR3 id disjointness verifier (``LeakageError``) against both locked samples;
* the centroid measurement kernel;
* out-of-sample evaluation at the locked floor, with the legacy 0.5 arcsec and zero floors
  and fresh-sample ``sigma_sys`` estimators strictly as side-by-side diagnostics;
* the realized-information summary against the BOED prediction of the queue job;
* ``recompute_large_n``: the offline re-derivation used by ``fermi-desk validate``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

import astropy.units as u
import numpy as np
from astropy.coordinates import SkyCoord, angular_separation
from astropy.wcs import WCS
from astropy.wcs.utils import proj_plane_pixel_scales
from scipy.special import betaln, digamma
from scipy.stats import beta as beta_dist
from scipy.stats import binom, kstest, norm

from fermi_desk.errors import LeakageError, SchemaValidationError, UnitValidationError
from fermi_desk.models import hephaistos
from fermi_desk.models.unwise_fits import AVOID_FIELDS, check_gaia_id

RULE_VERSION = "wise-large-n-v1"
W3_FWHM = 6.5 * u.arcsec  # Ren et al. 2026 Table 2 (the Gate #1 value)
ATLAS_PIXEL_SCALE = 1.375 * u.arcsec  # AllWISE Atlas coadd pixel scale
ALLWISE_MEAN_EPOCH_YR = 2010.5  # the Gate #1 approximation, unchanged
CUTOUT_SIZE = 60.0 * u.arcsec  # the Gate #1 cutout, unchanged
CORE_RADIUS_FWHM = 3.0  # pixels within 3 FWHM of the star must be finite (Gate #1)
CENTROID_ITERATIONS = 20  # Gate #1 windowed-centroid iterations
LEGACY_SIGMA_SYS = 0.5 * u.arcsec  # Suazo et al. 2024 Sec. 4 baseline
SIGMA_LEVELS = (3, 4, 5)
PATCH_STREAM = 0x4C4E  # "LN": never reuses the Gate #1 [seed, 0] or unWISE [seed, 0x554E57] draws
ORDER_STREAM = 0x4C4F  # per-patch candidate order: SeedSequence([seed, ORDER_STREAM, patch index])
BOOTSTRAP_STREAM = 0x4C42
MIN_WITHHELD = 1000  # a promoted campaign needs at least this many evaluated controls
MIN_PATCHES = 24
MIN_ABS_B = 30.0 * u.deg
MIN_PRIOR_SEPARATION = 6.0 * u.deg  # centre to centre, from every Gate #1 and unWISE patch
MIN_PATCH_SEPARATION = 12.0 * u.deg  # centre to centre, among the new patches
QUANTILES = (("p50", 0.50), ("p95", 0.95), ("p99", 0.99), ("p99p5", 0.995))
FLOOR_ROLES = {
    "locked_gate1": "PRIMARY: the frozen Gate #1 floor, evaluated strictly out of sample",
    "legacy_baseline": "side by side: legacy 0.5 arcsec baseline (Suazo et al. 2024)",
    "zero_floor": "side by side: statistical term only (no registration floor)",
    "fresh_robust_median": (
        "DIAGNOSTIC, in sample: floor re-estimated on these same stars; never replaces the "
        "locked Gate #1 value"
    ),
}
# Per-star fields copied into the outlier table so tail causes can be audited offline.
OUTLIER_KEYS = (
    "gaia_dr3_source_id",
    "allwise",
    "coadd_id",
    "patch_id",
    "l_deg",
    "b_deg",
    "offset_arcsec",
    "sigma_stat_arcsec",
    "allwise_catalog_offset_arcsec",
    "offset_position_angle_deg",
    "w3snr",
    "w3mpro",
    "w3rchi2",
    "w1mpro",
    "w2mpro",
    "nb",
    "na",
    "phot_g_mean_mag",
    "bp_rp",
    "parallax_mas",
    "pmra",
    "pmdec",
    "ruwe",
)


# ------------------------------------------------------------------ small helpers
def _angle(q: object, name: str, unit: u.UnitBase) -> float:
    if not isinstance(q, u.Quantity) or not q.unit.is_equivalent(u.deg):
        raise UnitValidationError(f"{name} must be an angle Quantity")
    return float(q.to_value(unit))


def level_false_alarm(k_sigma: int) -> float:
    """Nominal false-alarm probability of the ``k``-sigma centroid screen.

    Two-sided Gaussian-equivalent tail, the Gate #1 convention. ``k = 3`` is the frozen
    Gate #1 constant 0.0027 exactly (so the 3-sigma rows are like for like); 4 and 5 sigma
    use ``2 * (1 - Phi(k))``.
    """
    if k_sigma == 3:
        return hephaistos.RAYLEIGH_3SIGMA_FALSE_ALARM
    if k_sigma not in SIGMA_LEVELS:
        raise ValueError(f"unsupported sigma level {k_sigma!r}; allowed {SIGMA_LEVELS}")
    return float(2.0 * norm.sf(k_sigma))


def level_threshold(k_sigma: int) -> float:
    """Normalized offset ``r / sigma_tot`` above which the ``k``-sigma screen flags a star."""
    return float(math.sqrt(-2.0 * math.log(level_false_alarm(k_sigma))))


def sigma_stat(w3snr: float | np.ndarray) -> u.Quantity:
    """Per-axis statistical centroid scale ``FWHM / (2.355 SNR)`` (Ren et al. 2026 eq. 1)."""
    snr = np.asarray(w3snr, float)
    if np.any(snr <= 0) or not np.all(np.isfinite(snr)):
        raise ValueError("w3snr must be finite and > 0")
    return W3_FWHM / (hephaistos.FWHM_PER_SIGMA * snr)


def separation_arcsec(ra1_deg: float, dec1_deg: float, ra2_deg: float, dec2_deg: float) -> float:
    """Great-circle separation (Vincenty; the formula behind ``SkyCoord.separation``)."""
    sep = angular_separation(
        math.radians(ra1_deg), math.radians(dec1_deg), math.radians(ra2_deg), math.radians(dec2_deg)
    )
    return float(np.degrees(sep) * 3600.0)


# ----------------------------------------------------------- centroid measurement
class CentroidMeasurementError(ValueError):
    """A cutout on which the Gate #1 centroid measurement cannot be made.

    ``kind`` is ``centroid_diverged`` when the windowed centroid left the cutout: that
    outcome depends on the image content, so the campaign counts it separately and reports a
    conservative false-alarm rate that treats every such star as flagged.
    """

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def windowed_centroid(
    img: np.ndarray, x0: float, y0: float, s_pix: float, n_iter: int = CENTROID_ITERATIONS
) -> tuple[float, float]:
    """Gaussian-windowed (SExtractor-style) centroid: the Gate #1 estimator, verbatim.

    Median-subtracted image, window sigma ``s_pix``, ``n_iter`` iterations with each step
    clipped to +-1 pixel per axis, started from ``(x0, y0)`` (0-based pixel coordinates).
    """
    yy, xx = np.mgrid[0 : img.shape[0], 0 : img.shape[1]].astype(float)
    data = np.nan_to_num(img - np.nanmedian(img))
    x, y = float(x0), float(y0)
    for _ in range(n_iter):
        w = np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * s_pix**2)) * data
        norm_ = w.sum()
        if abs(norm_) < 1e-12:
            break
        dx = 2 * (w * (xx - x)).sum() / norm_
        dy = 2 * (w * (yy - y)).sum() / norm_
        x, y = x + float(np.clip(dx, -1, 1)), y + float(np.clip(dy, -1, 1))
    return x, y


def measure_w3_centroid(img: np.ndarray, wcs: WCS, ra: u.Quantity, dec: u.Quantity) -> dict:
    """Offset of the windowed W3 centroid from the (epoch-propagated) Gaia position.

    The Gate #1 measurement on one Atlas cutout. Two geometric checks are added, neither of
    which depends on where the centroid lands: the WCS must be on the native 1.375 arcsec
    Atlas pixels, and the cutout must contain every pixel within 3 FWHM of the star.
    Raises :class:`CentroidMeasurementError` otherwise.
    """
    ra_deg, dec_deg = _angle(ra, "ra", u.deg), _angle(dec, "dec", u.deg)
    img = np.asarray(img, float)
    if img.ndim != 2:
        raise CentroidMeasurementError("unusable_content", "cutout is not a 2-D image")
    pix = ATLAS_PIXEL_SCALE.to_value(u.arcsec)
    scales = proj_plane_pixel_scales(wcs) * 3600.0
    if not np.allclose(scales, pix, rtol=0.0, atol=1e-3):
        raise CentroidMeasurementError(
            "unusable_content",
            f"pixel scale {scales.tolist()} arcsec is not the native Atlas {pix} arcsec",
        )
    s_pix = W3_FWHM.to_value(u.arcsec) / hephaistos.FWHM_PER_SIGMA / pix
    gx, gy = (float(v) for v in wcs.world_to_pixel_values(ra_deg, dec_deg))
    core_pix = CORE_RADIUS_FWHM * W3_FWHM.to_value(u.arcsec) / pix
    ny, nx = img.shape
    if not (core_pix <= gx <= nx - 1 - core_pix and core_pix <= gy <= ny - 1 - core_pix):
        raise CentroidMeasurementError(
            "unusable_content", "cutout does not contain every pixel within 3 FWHM of the star"
        )
    yy, xx = np.mgrid[0:ny, 0:nx]
    core = (xx - gx) ** 2 + (yy - gy) ** 2 <= core_pix**2
    if not np.all(np.isfinite(img[core])):
        raise CentroidMeasurementError(
            "unusable_content", "non-finite pixels within 3 FWHM of the star"
        )
    cx, cy = windowed_centroid(img, gx, gy, s_pix)
    if not (0 <= cx < nx and 0 <= cy < ny):
        raise CentroidMeasurementError("centroid_diverged", "centroid left the cutout")
    cra, cdec = (float(v) for v in wcs.pixel_to_world_values(cx, cy))
    cos_dec = math.cos(math.radians(dec_deg))
    d_east = ((cra - ra_deg + 180.0) % 360.0 - 180.0) * cos_dec
    return {
        "w3_centroid_ra_deg": cra,
        "w3_centroid_dec_deg": cdec,
        "offset_arcsec": separation_arcsec(ra_deg, dec_deg, cra, cdec),
        "offset_position_angle_deg": float(math.degrees(math.atan2(d_east, cdec - dec_deg)) % 360),
        "gaia_xy": [gx, gy],
        "shape": [ny, nx],
    }


# ------------------------------------------------------------------ patch layout
@dataclass(frozen=True)
class PriorPatches:
    """Patch centres of a locked earlier sample (read-only): Gate #1 or the unWISE gate."""

    name: str
    patch_ids: tuple[str, ...]
    centres: SkyCoord
    radius: u.Quantity

    def __post_init__(self) -> None:
        if not isinstance(self.centres, SkyCoord) or self.centres.isscalar:
            raise UnitValidationError(f"{self.name}: centres must be a SkyCoord array")
        if len(self.patch_ids) != len(self.centres):
            raise ValueError(f"{self.name}: patch_ids and centres differ in length")
        _angle(self.radius, f"{self.name}.radius", u.deg)

    def unit_vectors(self) -> np.ndarray:
        gal = self.centres.galactic
        return _unit(gal.l.deg, gal.b.deg)


def _unit(l_deg: object, b_deg: object) -> np.ndarray:
    lon, lat = np.radians(np.atleast_1d(l_deg)), np.radians(np.atleast_1d(b_deg))
    return np.stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], axis=-1)


def _sep_deg(vec: np.ndarray, others: np.ndarray) -> np.ndarray:
    return np.degrees(np.arccos(np.clip(others @ vec, -1.0, 1.0)))


def _prior_limit(radius_deg: float, prior: PriorPatches, min_prior_deg: float) -> float:
    # Never less than the two cone radii: the cones themselves must not overlap.
    return max(min_prior_deg, radius_deg + _angle(prior.radius, "radius", u.deg))


def choose_large_n_patches(
    seed: int,
    gate1: PriorPatches,
    unwise: PriorPatches,
    *,
    n_patches: int,
    radius: u.Quantity = 2.0 * u.deg,
    min_abs_b: u.Quantity = MIN_ABS_B,
    min_prior_separation: u.Quantity = MIN_PRIOR_SEPARATION,
    min_patch_separation: u.Quantity = MIN_PATCH_SEPARATION,
    max_draws: int = 2_000_000,
) -> tuple[list[dict], int]:
    """Seeded isotropic patch centres for the large-N campaign.

    A draw is kept when its whole cone lies at ``|b| > min_abs_b``, clear of LMC/SMC/M31, at
    least ``min_prior_separation`` (and never less than the sum of the cone radii) from
    every Gate #1 and unWISE patch centre, and ``min_patch_separation`` from every patch
    already kept. Returns (patches, draws used).
    """
    if not isinstance(seed, int | np.integer):
        raise TypeError("seed must be an explicit integer")
    r_deg = _angle(radius, "radius", u.deg)
    b_min = _angle(min_abs_b, "min_abs_b", u.deg) + r_deg
    prior_min = _angle(min_prior_separation, "min_prior_separation", u.deg)
    sep_min = _angle(min_patch_separation, "min_patch_separation", u.deg)
    avoid = [(_unit(al, ab)[0], ar) for _, al, ab, ar in AVOID_FIELDS]
    priors = [(p, p.unit_vectors(), _prior_limit(r_deg, p, prior_min)) for p in (gate1, unwise)]
    rng = np.random.default_rng(np.random.SeedSequence([int(seed), PATCH_STREAM]))
    kept = np.empty((0, 3))
    out: list[dict] = []
    draws = 0
    while len(out) < n_patches and draws < max_draws:
        draws += 1
        l_deg = float(rng.uniform(0.0, 360.0))
        b_deg = float(np.degrees(np.arcsin(rng.uniform(-1.0, 1.0))))
        if abs(b_deg) <= b_min:
            continue
        vec = _unit(l_deg, b_deg)[0]
        if any(float(_sep_deg(vec, a[None, :])[0]) < ar + r_deg for a, ar in avoid):
            continue
        nearest = {}
        for prior, vecs, limit in priors:
            seps = _sep_deg(vec, vecs)
            if float(seps.min()) < limit:
                break
            nearest[prior.name] = (prior.patch_ids[int(np.argmin(seps))], float(seps.min()))
        else:
            if len(kept) and float(_sep_deg(vec, kept).min()) < sep_min:
                continue
            kept = np.vstack([kept, vec])
            icrs = SkyCoord(l=l_deg * u.deg, b=b_deg * u.deg, frame="galactic").icrs
            out.append(
                {
                    "patch_id": f"L{len(out) + 1:02d}",
                    "l_deg": l_deg,
                    "b_deg": b_deg,
                    "ra_deg": float(icrs.ra.deg),
                    "dec_deg": float(icrs.dec.deg),
                    "radius_deg": r_deg,
                    "nearest_gate1_patch_id": nearest[gate1.name][0],
                    "nearest_gate1_patch_separation_deg": nearest[gate1.name][1],
                    "nearest_unwise_patch_id": nearest[unwise.name][0],
                    "nearest_unwise_patch_separation_deg": nearest[unwise.name][1],
                }
            )
    if len(out) < n_patches:
        raise RuntimeError(f"only {len(out)} patches satisfy the separation constraints")
    return out, draws


def patch_layout_audit(
    patches: Sequence[Mapping],
    gate1: PriorPatches,
    unwise: PriorPatches,
    *,
    min_abs_b: u.Quantity = MIN_ABS_B,
    min_prior_separation: u.Quantity = MIN_PRIOR_SEPARATION,
    min_patch_separation: u.Quantity = MIN_PATCH_SEPARATION,
) -> dict:
    """Independent re-check of a patch layout (``SkyCoord.separation``, not the draw code).

    ``LeakageError`` when a cone comes closer than allowed to a Gate #1 or unWISE patch;
    ``SchemaValidationError`` when a cone reaches ``|b| <= min_abs_b``, overlaps LMC/SMC/M31
    or sits closer than ``min_patch_separation`` to another new patch.
    """
    b_min = _angle(min_abs_b, "min_abs_b", u.deg)
    prior_min = _angle(min_prior_separation, "min_prior_separation", u.deg)
    sep_min = _angle(min_patch_separation, "min_patch_separation", u.deg)
    ids = [str(p.get("patch_id", "?")) for p in patches]
    if len(set(ids)) != len(ids):
        raise SchemaValidationError("duplicate patch id")
    centres = [
        SkyCoord(l=float(p["l_deg"]) * u.deg, b=float(p["b_deg"]) * u.deg, frame="galactic")
        for p in patches
    ]
    nearest: dict[str, list[float]] = {gate1.name: [], unwise.name: []}
    for pid, p, c in zip(ids, patches, centres, strict=True):
        radius = float(p["radius_deg"])
        if abs(float(p["b_deg"])) - radius < b_min:
            raise SchemaValidationError(f"patch {pid} cone reaches |b| < {b_min:g} deg")
        for name, al, ab, ar in AVOID_FIELDS:
            away = float(c.separation(SkyCoord(l=al * u.deg, b=ab * u.deg, frame="galactic")).deg)
            if away < ar + radius:
                raise SchemaValidationError(f"patch {pid} overlaps the excluded field {name}")
        for prior in (gate1, unwise):
            limit = _prior_limit(radius, prior, prior_min)
            sep = float(c.separation(prior.centres).deg.min())
            if sep < limit:
                raise LeakageError(
                    f"patch {pid} lies {sep:.2f} deg from a locked {prior.name} patch "
                    f"(< {limit:g} deg): the cones would overlap or nearly touch"
                )
            nearest[prior.name].append(sep)
    mutual = math.inf
    for i in range(len(centres)):
        for j in range(i + 1, len(centres)):
            sep = float(centres[i].separation(centres[j]).deg)
            if sep < sep_min:
                raise SchemaValidationError(
                    f"patches {ids[i]} and {ids[j]} are {sep:.2f} deg apart (< {sep_min:g} deg)"
                )
            mutual = min(mutual, sep)
    return {
        "n_patches": len(ids),
        "min_abs_b_required_deg": b_min,
        "min_cone_abs_b_deg": min(
            (abs(float(p["b_deg"])) - float(p["radius_deg"]) for p in patches), default=None
        ),
        "min_patch_separation_required_deg": sep_min,
        "min_patch_separation_deg": None if math.isinf(mutual) else mutual,
        "min_prior_separation_required_deg": prior_min,
        "n_gate1_patches": len(gate1.patch_ids),
        "min_gate1_separation_deg": min(nearest[gate1.name], default=None),
        "n_unwise_patches": len(unwise.patch_ids),
        "min_unwise_separation_deg": min(nearest[unwise.name], default=None),
        "avoided_fields": [n for n, *_ in AVOID_FIELDS],
    }


# ------------------------------------------------------------------- disjointness
def assert_disjoint_from_prior_samples(
    fresh_ids: Iterable, gate1_ids: Iterable, unwise_ids: Iterable
) -> dict:
    """Zero Gaia DR3 id overlap with BOTH locked samples, else ``LeakageError``.

    ``fresh_ids`` must be decimal strings (ruling v0.2.1-R4); the locked ids may be the
    integers the v0.1.x Gate #1 file stores or the strings of the unWISE file.
    """
    fresh = [check_gaia_id(s) for s in fresh_ids]
    if len(set(fresh)) != len(fresh):
        raise SchemaValidationError("duplicate gaia_dr3_source_id in the large-N sample")
    out = {"n_fresh": len(fresh)}
    for name, locked in (("gate1", gate1_ids), ("unwise", unwise_ids)):
        locked_set = {str(int(s)) for s in locked}
        shared = sorted(set(fresh) & locked_set, key=int)
        if shared:
            label = {
                "gate1": "locked Gate #1 sample (wise_sigma_sys_control.json)",
                "unwise": "locked unWISE W3 sample (unwise_w3_gate_withheld.json)",
            }[name]
            raise LeakageError(
                f"{len(shared)} star(s) of the {label} appear in the large-N withheld sample "
                f"(e.g. Gaia DR3 {shared[0]})"
            )
        out[f"n_{name}_locked"] = len(locked_set)
        out[f"n_shared_with_{name}"] = 0
    return out


# --------------------------------------------------------------------- evaluation
def _rate(k: int, n: int) -> dict:
    lo, hi = hephaistos.clopper_pearson(k, n)
    return {"n_flagged": k, "n_stars": n, "rate": k / n, "clopper_pearson_95": [lo, hi]}


def floor_statistics(z: np.ndarray) -> dict:
    """Tail and shape statistics of normalized offsets ``z = r / sigma_tot`` against Rayleigh.

    ``screen``: the k-sigma centroid screen in the Gate #1 convention (flag when
    ``z > sqrt(-2 ln p_k)``, ``p_k`` the two-sided Gaussian-equivalent tail).
    ``normalized_offset_tail``: the raw exceedance of ``z > k`` against ``exp(-k^2 / 2)``.
    """
    z = np.asarray(z, float)
    n = int(z.size)
    if n == 0 or np.any(z < 0) or not np.all(np.isfinite(z)):
        raise ValueError("normalized offsets must be non-empty, finite and >= 0")
    screen, raw = {}, {}
    for k in SIGMA_LEVELS:
        p, thr = level_false_alarm(k), level_threshold(k)
        flagged = int((z > thr).sum())
        screen[str(k)] = {
            **_rate(flagged, n),
            "nominal_false_alarm": p,
            "threshold_normalized_offset": thr,
            "expected_count_under_rayleigh": n * p,
            "excess_ratio": (flagged / n) / p,
            "binomial_p_at_least_k_given_nominal": float(binom.sf(flagged - 1, n, p)),
        }
        expect = math.exp(-(k**2) / 2.0)
        above = int((z > k).sum())
        raw[str(k)] = {
            **_rate(above, n),
            "threshold_normalized_offset": float(k),
            "rayleigh_expectation": expect,
            "expected_count_under_rayleigh": n * expect,
            "excess_ratio": (above / n) / expect,
            "binomial_p_at_least_k_given_rayleigh": float(binom.sf(above - 1, n, expect)),
        }
    ks = kstest(z, lambda x: 1.0 - np.exp(-(np.asarray(x) ** 2) / 2.0))
    quantiles = {name: float(np.quantile(z, q)) for name, q in QUANTILES}
    quantiles["max"] = float(z.max())
    expected = {name: math.sqrt(-2.0 * math.log(1.0 - q)) for name, q in QUANTILES}
    # Median of the largest of n unit-Rayleigh draws.
    expected["max"] = math.sqrt(-2.0 * math.log(-math.expm1(math.log(0.5) / n)))
    return {
        "n_stars": n,
        "screen": screen,
        "normalized_offset_tail": raw,
        "ks_rayleigh_statistic": float(ks.statistic),
        "ks_rayleigh_p_value": float(ks.pvalue),
        "normalized_offset_quantiles": quantiles,
        "rayleigh_expected_quantiles": expected,
    }


def _control_arrays(controls: Sequence[Mapping]) -> tuple[np.ndarray, np.ndarray]:
    r = np.array([float(c["offset_arcsec"]) for c in controls])
    s = sigma_stat(np.array([float(c["w3snr"]) for c in controls])).to_value(u.arcsec)
    for c, s_i in zip(controls, s, strict=True):
        stored = c.get("sigma_stat_arcsec")
        if stored is not None and not math.isclose(float(stored), s_i, rel_tol=0, abs_tol=1e-12):
            raise SchemaValidationError(
                f"star {c.get('gaia_dr3_source_id')}: sigma_stat_arcsec is not FWHM / (2.355 SNR)"
            )
    if r.size == 0 or np.any(r < 0) or not np.all(np.isfinite(r)):
        raise ValueError("offsets must be non-empty, finite and >= 0")
    return r, s


def evaluate_large_n(
    controls: Sequence[Mapping],
    locked_sigma_sys: u.Quantity,
    *,
    seed: int,
    n_boot: int = 1000,
    n_centroid_diverged: int = 0,
) -> dict:
    """Out-of-sample evaluation of withheld controls against the locked Gate #1 floor.

    ``controls`` carry ``offset_arcsec``, ``w3snr``, ``patch_id`` and
    ``gaia_dr3_source_id`` (plus audit metadata). The locked floor is an input and is never
    refitted; the fresh-sample estimators and the floor built from them are diagnostics.
    ``n_centroid_diverged`` stars (centroid left the cutout) are not in ``controls``; the
    conservative rows treat each of them as flagged at every level.
    """
    if not isinstance(seed, int | np.integer):
        raise TypeError("seed must be an explicit integer")
    sys_locked = _angle(locked_sigma_sys, "locked_sigma_sys", u.arcsec)
    if sys_locked <= 0:
        raise ValueError("the locked sigma_sys must be > 0")
    if n_centroid_diverged < 0:
        raise ValueError("n_centroid_diverged must be >= 0")
    ids = [check_gaia_id(c["gaia_dr3_source_id"]) for c in controls]
    r, s = _control_arrays(controls)
    n = int(r.size)
    r_q, s_q = r * u.arcsec, s * u.arcsec
    fresh = {
        name: float(fn(r_q, s_q).to_value(u.arcsec))
        for name, fn in hephaistos.SIGMA_SYS_ESTIMATORS.items()
    }
    rng = np.random.default_rng(np.random.SeedSequence([int(seed), BOOTSTRAP_STREAM]))
    boot = hephaistos.sigma_sys_bootstrap(r_q, s_q, rng, n_boot, "robust_median")
    floors_arcsec = {
        "locked_gate1": sys_locked,
        "legacy_baseline": LEGACY_SIGMA_SYS.to_value(u.arcsec),
        "zero_floor": 0.0,
        "fresh_robust_median": fresh["robust_median"],
    }
    floors = {}
    for name, sys_arcsec in floors_arcsec.items():
        z = r / np.sqrt(s**2 + sys_arcsec**2)
        floors[name] = {
            "sigma_sys_arcsec": sys_arcsec,
            "role": FLOOR_ROLES[name],
            "out_of_sample": name != "fresh_robust_median",
            **floor_statistics(z),
        }
    z_locked = r / np.sqrt(s**2 + sys_locked**2)
    thresholds = {k: level_threshold(k) for k in SIGMA_LEVELS}
    outliers = []
    for i in np.argsort(-z_locked, kind="stable"):
        if z_locked[i] <= thresholds[3]:
            break
        c = controls[int(i)]
        outliers.append(
            {
                **{key: c.get(key) for key in OUTLIER_KEYS},
                "normalized_offset_locked_floor": float(z_locked[i]),
                "exceeds_sigma_levels": [k for k in SIGMA_LEVELS if z_locked[i] > thresholds[k]],
            }
        )
    per_patch = []
    for pid in sorted({str(c["patch_id"]) for c in controls}):
        mine = np.array([str(c["patch_id"]) == pid for c in controls])
        per_patch.append(
            {
                "patch_id": pid,
                "n_stars": int(mine.sum()),
                "n_flagged_3sigma_locked_floor": int((z_locked[mine] > thresholds[3]).sum()),
                "median_normalized_offset_locked_floor": float(np.median(z_locked[mine])),
                "max_normalized_offset_locked_floor": float(z_locked[mine].max()),
            }
        )
    nd = int(n_centroid_diverged)
    conservative = {
        str(k): _rate(floors["locked_gate1"]["screen"][str(k)]["n_flagged"] + nd, n + nd)
        for k in SIGMA_LEVELS
    }
    return {
        "rule_version": RULE_VERSION,
        "n_withheld": n,
        "n_unique_stars": len(set(ids)),
        "sigma_levels": {
            str(k): {
                "nominal_false_alarm": level_false_alarm(k),
                "threshold_normalized_offset": thresholds[k],
            }
            for k in SIGMA_LEVELS
        },
        "floors": floors,
        "fresh_sigma_sys": {
            "diagnostic_only": True,
            "note": (
                "estimated on the withheld sample itself, side by side only: the locked Gate #1 "
                "floor is never refitted or replaced"
            ),
            "by_estimator_arcsec": fresh,
            "bootstrap": {
                "estimator": "robust_median",
                "n_boot": int(n_boot),
                "rng": f"SeedSequence([{int(seed)}, {BOOTSTRAP_STREAM}])",
                "p16_p84_arcsec": [float(np.percentile(boot, 16)), float(np.percentile(boot, 84))],
                "p2p5_p97p5_arcsec": [
                    float(np.percentile(boot, 2.5)),
                    float(np.percentile(boot, 97.5)),
                ],
            },
            "median_offset_arcsec": float(np.median(r)),
            "median_sigma_stat_arcsec": float(np.median(s)),
        },
        "centroid_diverged": {
            "n_stars": nd,
            "policy": (
                "stars whose windowed centroid left the 60 arcsec cutout have no offset and are "
                "not in the sample; the conservative rows count each as flagged at every level"
            ),
            "locked_floor_conservative": conservative,
        },
        "outliers_above_3sigma_locked_floor": outliers,
        "per_patch": per_patch,
    }


# ------------------------------------------------------------ realized information
def binomial_rate_eig_bits(n: int, rates: Mapping[str, float]) -> float:
    """``I(C; K)`` in bits for a uniform prior over ``rates`` and ``K ~ Binomial(n, rate_C)``.

    The definition behind the queue job's registered EIG
    (``queue.runners.eig_control_fields``), computed here without the queue.
    """
    if n < 1 or not rates:
        raise ValueError("need n >= 1 and at least one rate")
    alphas = np.array([float(v) for v in rates.values()])
    if np.any(alphas < 0) or np.any(alphas >= 1):
        raise ValueError("rates must lie in [0, 1)")
    k_max = int(max(binom.isf(1e-15, n, a) for a in alphas)) + 1
    k = np.arange(0, min(k_max, n) + 1)
    pmf = np.stack([binom.pmf(k, n, a) for a in alphas])
    mix = pmf.mean(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        term = np.where(pmf > 0, pmf * np.log2(pmf / mix), 0.0)
    return float(term.sum() / len(alphas))


def _beta_kl_bits(a1: float, b1: float, a0: float, b0: float) -> float:
    """KL(Beta(a1, b1) || Beta(a0, b0)) in bits."""
    nats = (
        betaln(a0, b0)
        - betaln(a1, b1)
        + (a1 - a0) * digamma(a1)
        + (b1 - b0) * digamma(b1)
        + (a0 - a1 + b0 - b1) * digamma(a1 + b1)
    )
    return float(nats / math.log(2.0))


def information_summary(
    n_withheld: int,
    n_flagged_3sigma: int,
    *,
    gate1_n: int,
    gate1_flagged: int,
    calibration_rates: Mapping[str, float],
    predicted_n_control_stars: int,
) -> dict:
    """Realized outcome against the BOED prediction of ``wise_independent_control_fields``.

    The queue job's EIG is ``I(C; K)`` about which illustrative IR calibration ``C`` holds,
    with ``K ~ Binomial(n_control, alpha_C)`` false positives of the full Hephaistos
    selection among ``n_control`` blend-free stars (``alpha_C`` between 1.1e-6 and 5.5e-5).
    The campaign measures a different, single-screen quantity (the centroid screen's
    3-sigma false-alarm rate, nominal 2.7e-3) on far fewer stars, so three numbers are
    reported and never mixed: the registered prediction, the same definition at the realized
    sample size, and the Bayesian update of the screen's false-alarm rate itself.
    """
    n, k = int(n_withheld), int(n_flagged_3sigma)
    if n < 1 or not 0 <= k <= n:
        raise ValueError("need n_withheld >= 1 and 0 <= n_flagged_3sigma <= n_withheld")
    if gate1_n < 1 or not 0 <= gate1_flagged <= gate1_n:
        raise ValueError("invalid Gate #1 withheld counts")
    rates = {str(c): float(a) for c, a in calibration_rates.items()}
    nominal = level_false_alarm(3)
    predicted = binomial_rate_eig_bits(int(predicted_n_control_stars), rates)
    at_realized = binomial_rate_eig_bits(n, rates)
    # Jeffreys prior Beta(1/2, 1/2) on the screen's false-alarm rate, updated in sequence.
    a0, b0 = 0.5 + gate1_flagged, 0.5 + gate1_n - gate1_flagged
    a1, b1 = a0 + k, b0 + n - k
    alone = (0.5 + k, 0.5 + n - k)
    return {
        "linked_archival_job": "wise_independent_control_fields",
        "predicted": {
            "eig_bits": predicted,
            "n_control_stars": int(predicted_n_control_stars),
            "definition": (
                "I(C;K), uniform prior over the illustrative IR calibrations C, K ~ "
                "Binomial(n_control, alpha_C) false-positive flags among blend-free controls"
            ),
            "data_tier": "illustrative_calibration",
        },
        "same_definition_at_realized_n": {
            "eig_bits": at_realized,
            "n_control_stars": n,
            "fraction_of_prediction": at_realized / predicted if predicted > 0 else None,
            "note": (
                "what a sample of this size can deliver under the job's own definition: the "
                "registered prediction assumed n_control = "
                f"{int(predicted_n_control_stars):,} stars"
            ),
        },
        "commensurability": {
            "screen_nominal_false_alarm": nominal,
            "largest_calibration_false_positive_rate": max(rates.values()),
            "commensurable": bool(nominal <= max(rates.values())),
            "note": (
                "alpha_C is the end-to-end false-positive rate per source of the full "
                "Hephaistos selection; the campaign counts 3-sigma flags of ONE screen whose "
                "nominal rate alone exceeds every alpha_C. The flag count is therefore not the "
                "K of the job's model, and no posterior over C is derived from it"
            ),
        },
        "screen_false_alarm_update": {
            "quantity": "3-sigma centroid-screen false-alarm rate at the locked Gate #1 floor",
            "prior": {
                "distribution": "Beta",
                "a": a0,
                "b": b0,
                "basis": f"Jeffreys Beta(1/2, 1/2) updated with the Gate #1 withheld half "
                f"({gate1_flagged}/{gate1_n})",
                "mean": a0 / (a0 + b0),
                "upper_95": float(beta_dist.ppf(0.95, a0, b0)),
            },
            "posterior": {
                "distribution": "Beta",
                "a": a1,
                "b": b1,
                "basis": f"prior updated with the large-N withheld sample ({k}/{n})",
                "mean": a1 / (a1 + b1),
                "upper_95": float(beta_dist.ppf(0.95, a1, b1)),
            },
            "large_n_alone": {
                "distribution": "Beta",
                "a": alone[0],
                "b": alone[1],
                "basis": f"Jeffreys Beta(1/2, 1/2) updated with the large-N sample only ({k}/{n})",
                "mean": alone[0] / (alone[0] + alone[1]),
                "upper_95": float(beta_dist.ppf(0.95, *alone)),
            },
            "realized_information_bits": _beta_kl_bits(a1, b1, a0, b0),
            "definition": "KL(posterior || prior) in bits",
            "nominal_false_alarm": nominal,
            "posterior_probability_rate_exceeds_nominal": float(beta_dist.sf(nominal, a1, b1)),
        },
    }


# ---------------------------------------------------------- offline recomputation
def recompute_large_n(payload: Mapping) -> dict:
    """Re-derive every stored statistic of a large-N payload from its per-star table.

    Offline and deterministic. Returns the blocks a verifier compares with the stored ones:
    ``evaluation`` (from the stored offsets, W3 SNRs and the stored locked floor),
    ``information`` (from the stored counts and rates) and the per-star geometric checks
    (each stored offset is the great-circle separation of its two stored positions).
    """
    sample = payload["sample"]
    controls = sample["controls"]
    cfg = payload["evaluation_config"]
    worst = 0.0
    for c in controls:
        sep = separation_arcsec(
            float(c["gaia_ra_epoch_wise_deg"]),
            float(c["gaia_dec_epoch_wise_deg"]),
            float(c["w3_centroid_ra_deg"]),
            float(c["w3_centroid_dec_deg"]),
        )
        worst = max(worst, abs(sep - float(c["offset_arcsec"])))
    evaluation = evaluate_large_n(
        controls,
        float(payload["locked_inputs"]["sigma_sys_arcsec"]) * u.arcsec,
        seed=int(payload["rng_seed"]),
        n_boot=int(cfg["n_boot"]),
        n_centroid_diverged=int(cfg["n_centroid_diverged"]),
    )
    info_cfg = payload["information"]["inputs"]
    information = information_summary(
        evaluation["n_withheld"],
        evaluation["floors"]["locked_gate1"]["screen"]["3"]["n_flagged"],
        gate1_n=int(info_cfg["gate1_withheld_n"]),
        gate1_flagged=int(info_cfg["gate1_withheld_flagged"]),
        calibration_rates=info_cfg["calibration_false_positive_rates"],
        predicted_n_control_stars=int(info_cfg["predicted_n_control_stars"]),
    )
    return {
        "evaluation": evaluation,
        "information": information,
        "max_offset_separation_residual_arcsec": worst,
        "n_controls": len(controls),
    }


# ------------------------------------------------- SYNTHETIC rehearsal fixtures only
def synthetic_atlas_cutout(
    rng: np.random.Generator,
    ra: u.Quantity,
    dec: u.Quantity,
    w3snr: float,
    shift: u.Quantity,
    *,
    npix: int = 45,
    psf_fwhm: u.Quantity = W3_FWHM,
) -> tuple[np.ndarray, WCS]:
    """A SYNTHETIC Atlas-like W3 cutout (``synthetic_proxy``): Gaussian PSF plus white noise.

    The star sits ``shift`` (east, north) from the Gaia position, which is the cutout centre
    up to a random sub-pixel phase. Pixel noise gives optimal PSF photometry the stated
    SNR. ``psf_fwhm`` is the Gaussian FWHM of the drawn source: the nominal W3 beam by
    default, or the wider empirical Atlas coadd PSF when a caller asks for an Atlas-scale
    stamp. For the dry-run rehearsal, synthetic controls and offline tests only; never
    promoted.
    """
    if not isinstance(rng, np.random.Generator):
        raise TypeError("rng must be an explicit numpy.random.Generator")
    ra_deg, dec_deg = _angle(ra, "ra", u.deg), _angle(dec, "dec", u.deg)
    if not isinstance(shift, u.Quantity) or shift.shape != (2,):
        raise UnitValidationError("shift must be a 2-vector angle Quantity (east, north)")
    fwhm = _angle(psf_fwhm, "psf_fwhm", u.arcsec)
    if not fwhm > 0.0:
        raise UnitValidationError("psf_fwhm must be positive")
    pix = ATLAS_PIXEL_SCALE.to_value(u.arcsec)
    east, north = (float(v) / pix for v in shift.to_value(u.arcsec))
    c = (npix - 1) / 2.0
    gx, gy = c + rng.uniform(-0.5, 0.5), c + rng.uniform(-0.5, 0.5)
    s_pix = fwhm / hephaistos.FWHM_PER_SIGMA / pix
    yy, xx = np.mgrid[0:npix, 0:npix].astype(float)
    # East is towards -x (CD1_1 < 0), north towards +y.
    psf = np.exp(-((xx - (gx - east)) ** 2 + (yy - (gy + north)) ** 2) / (2 * s_pix**2))
    psf /= 2 * np.pi * s_pix**2
    noise = 1.0 / (float(w3snr) * math.sqrt(4.0 * math.pi) * s_pix)
    img = psf + rng.normal(0.0, noise, psf.shape) + 5.0  # arbitrary sky pedestal
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wcs.wcs.crval = [ra_deg, dec_deg]
    wcs.wcs.crpix = [gx + 1.0, gy + 1.0]
    wcs.wcs.cd = [[-pix / 3600.0, 0.0], [0.0, pix / 3600.0]]
    return img, wcs
