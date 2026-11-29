"""Canonical candidate cone pool of the low-latitude W3 crowding-boundary mission
(v0.3 Pilot Mission 2, ``wise_low_latitude_crowding_boundary``).

The mission asks whether the W3 image-centroid screen keeps its |b| > 30 deg false-alarm
rate at 10 deg < |b| < 30 deg under the frozen Gate #1 floor. Its sky cones are not chosen
by anyone: a drand quicknet round draws them from the pool built here, which is committed
in the mission's frozen Phase-0 spec before the round exists.

The pool is a deterministic construction with no random number generator:

1. the Fibonacci lattice of ``LATTICE_POINTS`` points on the sphere, in Galactic
   coordinates, in index order (north to south);
2. each point is converted to ICRS and rounded to ``COORD_DECIMALS`` decimals, and every
   test below is made on that rounded position, i.e. on exactly what the spec publishes;
3. a point is kept when its whole cone lies strictly inside ``BAND_MIN_ABS_B`` < |b| <
   ``BAND_MAX_ABS_B``, clear of LMC / SMC / M31, at least ``MIN_PRIOR_SEPARATION`` (and
   never less than the sum of the two cone radii) from every patch centre of the three
   locked samples (Gate #1, the unWISE gate, the large-N campaign), and at least
   ``MIN_POOL_SEPARATION`` from every point already kept.

``audit_low_latitude_pool`` re-checks a published pool independently
(``SkyCoord.separation``, not the construction code).

Pure: no file or network I/O; angles cross the module boundary as astropy Quantities or
as the canonical decimal strings of the mission spec.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

import astropy.units as u
import numpy as np
from astropy.coordinates import SkyCoord

from fermi_desk.errors import LeakageError, SchemaValidationError, UnitValidationError
from fermi_desk.models import hephaistos, wise_large_n
from fermi_desk.models.unwise_fits import AVOID_FIELDS
from fermi_desk.models.wise_large_n import PriorPatches

RULE_VERSION = "wise-low-latitude-pool-v1"
BAND_MIN_ABS_B = 10.0 * u.deg
BAND_MAX_ABS_B = 30.0 * u.deg
CONE_RADIUS = 2.0 * u.deg
MIN_POOL_SEPARATION = 12.0 * u.deg  # centre to centre, among the pool's cones
MIN_PRIOR_SEPARATION = 6.0 * u.deg  # centre to centre, from every locked patch
LATTICE_POINTS = 4096
COORD_DECIMALS = 4  # 1e-4 deg = 0.36 arcsec: far below every separation tested here
_GOLDEN = (1.0 + math.sqrt(5.0)) / 2.0


def _deg(q: object, name: str) -> float:
    if not isinstance(q, u.Quantity) or not q.unit.is_equivalent(u.deg):
        raise UnitValidationError(f"{name} must be an angle Quantity")
    return float(q.to_value(u.deg))


def canonical_degrees(value: float, decimals: int = COORD_DECIMALS) -> str:
    """A coordinate as the canonical decimal string of the mission spec.

    Fixed ``decimals``, then trailing zeros and a trailing point removed; never ``-0``.
    """
    text = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def fibonacci_lattice(n_points: int = LATTICE_POINTS) -> tuple[np.ndarray, np.ndarray]:
    """``(l_deg, b_deg)`` of the ``n_points`` Fibonacci lattice, in index order.

    Point ``i`` has ``sin b = 1 - (2 i + 1) / n`` and ``l = 360 deg * frac(i / phi)`` with
    ``phi`` the golden ratio: a near-uniform covering of the sphere with no free parameter.
    """
    if type(n_points) is not int or n_points < 1:
        raise ValueError("n_points must be a positive integer")
    index = np.arange(n_points, dtype=float)
    b_deg = np.degrees(np.arcsin(1.0 - (2.0 * index + 1.0) / n_points))
    l_deg = (360.0 * index / _GOLDEN) % 360.0
    return l_deg, b_deg


def _unit(l_deg: np.ndarray, b_deg: np.ndarray) -> np.ndarray:
    lon, lat = np.radians(np.atleast_1d(l_deg)), np.radians(np.atleast_1d(b_deg))
    return np.stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], axis=-1)


def _sep_deg(vec: np.ndarray, others: np.ndarray) -> np.ndarray:
    return np.degrees(np.arccos(np.clip(others @ vec, -1.0, 1.0)))


def low_latitude_pool(
    priors: Sequence[PriorPatches],
    *,
    n_lattice: int = LATTICE_POINTS,
    radius: u.Quantity = CONE_RADIUS,
    band_min_abs_b: u.Quantity = BAND_MIN_ABS_B,
    band_max_abs_b: u.Quantity = BAND_MAX_ABS_B,
    min_prior_separation: u.Quantity = MIN_PRIOR_SEPARATION,
    min_pool_separation: u.Quantity = MIN_POOL_SEPARATION,
) -> list[dict]:
    """The canonical candidate pool, in construction order.

    Each cone is ``{cone_id, ra_deg, dec_deg, radius_deg, l_deg, b_deg, lattice_index}``:
    the first four are the canonical strings the mission spec publishes; ``l_deg`` /
    ``b_deg`` are the Galactic coordinates of that published (rounded) ICRS position.
    """
    r_deg = _deg(radius, "radius")
    lo = _deg(band_min_abs_b, "band_min_abs_b") + r_deg
    hi = _deg(band_max_abs_b, "band_max_abs_b") - r_deg
    prior_min = _deg(min_prior_separation, "min_prior_separation")
    sep_min = _deg(min_pool_separation, "min_pool_separation")
    if not lo < hi:
        raise ValueError("the latitude band is narrower than the cone diameter")

    l_lat, b_lat = fibonacci_lattice(n_lattice)
    icrs = SkyCoord(l=l_lat * u.deg, b=b_lat * u.deg, frame="galactic").icrs
    ra = np.round(icrs.ra.deg, COORD_DECIMALS) % 360.0
    dec = np.round(icrs.dec.deg, COORD_DECIMALS)
    published = SkyCoord(ra=ra * u.deg, dec=dec * u.deg, frame="icrs").galactic
    l_pub, b_pub = published.l.deg, published.b.deg
    vectors = _unit(l_pub, b_pub)

    avoid = [(_unit(al, ab)[0], ar + r_deg) for _, al, ab, ar in AVOID_FIELDS]
    locked = [
        (prior.unit_vectors(), max(prior_min, r_deg + _deg(prior.radius, "prior radius")))
        for prior in priors
    ]
    kept = np.empty((0, 3))
    pool: list[dict] = []
    for i in range(n_lattice):
        if not lo < abs(float(b_pub[i])) < hi:
            continue
        vec = vectors[i]
        if any(float(_sep_deg(vec, centre[None, :])[0]) < limit for centre, limit in avoid):
            continue
        if any(float(_sep_deg(vec, centres).min()) < limit for centres, limit in locked):
            continue
        if len(kept) and float(_sep_deg(vec, kept).min()) < sep_min:
            continue
        kept = np.vstack([kept, vec])
        pool.append(
            {
                "cone_id": f"ll{len(pool) + 1:03d}",
                "ra_deg": canonical_degrees(float(ra[i])),
                "dec_deg": canonical_degrees(float(dec[i])),
                "radius_deg": canonical_degrees(r_deg),
                "l_deg": float(l_pub[i]),
                "b_deg": float(b_pub[i]),
                "lattice_index": i,
            }
        )
    return pool


INJECTION_STREAM = 0x494E4A  # "INJ": the synthetic injection-recovery control stream
# The control is a pipeline-liveness check, not a model of a blend: the WHOLE synthetic
# source (displaced flux fraction 1, no component left on the catalogue position) sits
# INJECTION_SHIFT from the catalogue position on an Atlas-scale stamp.
#
# - INJECTION_PSF_FWHM is the empirical Gaussian FWHM of the AllWISE Atlas W3 coadd PSF
#   measured in Public-Launch Gate #2 (data/calibrations/wise_fits_gate2_withheld.json,
#   empirical_psf.fwhm_gaussian_arcsec). `fermi-desk validate` checks the constant against
#   that pinned artifact. The Atlas coadd PSF is about twice the nominal 6.5 arcsec beam.
# - The screen is NOT touched: sigma_stat = 6.5 arcsec / (2.355 SNR) and the locked floor,
#   exactly as Gate #1 froze them. At the floor 0.4356 arcsec its 3-sigma cutoff is
#   1.91 arcsec at W3 SNR 8 and 1.57 arcsec at SNR 20.
# - 6 arcsec is 0.44 of the Atlas FWHM: inside the 60 arcsec cutout (30 arcsec half-size)
#   and the 19.5 arcsec core radius, and within reach of the Gate #1 kernel's 20 clipped
#   iterations. Measured on 4,000 white-noise stamps per SNR (v0.3.0c audit), the frozen
#   screen recovers 98.5% at SNR 8, 99.9% at SNR 12 and 100% at SNR 20. The 3 arcsec
#   displacement of the v0.2.3 rehearsal reaches only 84% at SNR 8 on such a stamp.
# - With no displacement the same stamps trip the screen 52% (SNR 8) to 9% (SNR 20) of the
#   time: white noise under a 13.7 arcsec PSF is a far noisier centroid than a real Atlas
#   coadd, whose noise is correlated on the PSF scale. The stamps are therefore a
#   conservative liveness test and never a calibration of the real-sky false-alarm rate.
INJECTION_SHIFT = 6.0 * u.arcsec
INJECTION_PSF_FWHM = 13.69028686114544 * u.arcsec
INJECTION_DISPLACED_FLUX_FRACTION = 1.0


def injection_control_recovered(
    derived_seed: bytes,
    source_id: str,
    ra: u.Quantity,
    dec: u.Quantity,
    w3snr: float,
    sigma_sys: u.Quantity,
    *,
    shift: u.Quantity = INJECTION_SHIFT,
    psf_fwhm: u.Quantity = INJECTION_PSF_FWHM,
    three_sigma_false_alarm: float = hephaistos.RAYLEIGH_3SIGMA_FALSE_ALARM,
) -> bool:
    """The synthetic injection-recovery control of one measured star (``synthetic_proxy``).

    An in-memory Atlas-scale W3 cutout (Gaussian PSF of FWHM ``psf_fwhm``, white noise
    giving optimal PSF photometry the star's own catalog ``w3snr``) whose whole source is
    displaced by ``shift`` at a seeded position angle is measured with the Gate #1 centroid
    kernel; the control is *recovered* when the frozen 3-sigma screen at ``sigma_sys`` flags
    it. The screen is the mission's own (``sigma_stat`` from the nominal 6.5 arcsec beam);
    nothing is retuned for the control. It shows that the measurement chain, at this star's
    noise level, reports an off-centre source as off-centre, so a null is not the silence of
    a dead pipeline. It is not a blend model, says nothing about the real sky and never
    enters a false-alarm count.

    Seeded by ``SeedSequence([int(derived_seed[:8]), INJECTION_STREAM, int(source_id) mod
    2**31])`` with the 32-byte seed of the mission's witnessed assignment: the angle is the
    generator's first uniform draw, the cutout its next draws.
    """
    if type(derived_seed) is not bytes or len(derived_seed) != 32:
        raise ValueError("derived_seed must be exactly 32 raw bytes")
    floor = _arcsec(sigma_sys, "sigma_sys")
    size = _arcsec(shift, "shift")
    rng = np.random.default_rng(
        np.random.SeedSequence(
            [int.from_bytes(derived_seed[:8], "big"), INJECTION_STREAM, int(source_id) % 2**31]
        )
    )
    angle = float(rng.uniform(0.0, 2.0 * math.pi))
    vector = np.array([size * math.sin(angle), size * math.cos(angle)]) * u.arcsec
    image, wcs = wise_large_n.synthetic_atlas_cutout(
        rng, ra, dec, float(w3snr), vector, psf_fwhm=psf_fwhm
    )
    try:
        measured = wise_large_n.measure_w3_centroid(image, wcs, ra, dec)
    except wise_large_n.CentroidMeasurementError as exc:
        # A centroid that leaves the cutout was displaced far enough to be seen.
        return exc.kind == "centroid_diverged"
    sigma_stat = float(wise_large_n.sigma_stat(w3snr).to_value(u.arcsec))
    z = measured["offset_arcsec"] / math.hypot(sigma_stat, floor)
    return z > math.sqrt(-2.0 * math.log(three_sigma_false_alarm))


def _arcsec(q: object, name: str) -> float:
    if not isinstance(q, u.Quantity) or not q.unit.is_equivalent(u.arcsec):
        raise UnitValidationError(f"{name} must be an angle Quantity")
    return float(q.to_value(u.arcsec))


def audit_low_latitude_pool(
    cones: Sequence[Mapping],
    priors: Sequence[PriorPatches],
    *,
    band_min_abs_b: u.Quantity = BAND_MIN_ABS_B,
    band_max_abs_b: u.Quantity = BAND_MAX_ABS_B,
    min_prior_separation: u.Quantity = MIN_PRIOR_SEPARATION,
    min_pool_separation: u.Quantity = MIN_POOL_SEPARATION,
) -> dict:
    """Independent re-check of a published pool (``SkyCoord.separation``).

    ``cones`` carry ``cone_id`` and the published ``ra_deg`` / ``dec_deg`` / ``radius_deg``
    strings. ``LeakageError`` when a cone comes closer than allowed to a locked patch;
    ``SchemaValidationError`` when a cone leaves the latitude band, overlaps LMC / SMC /
    M31 or sits closer than ``min_pool_separation`` to another cone of the pool.
    """
    lo, hi = _deg(band_min_abs_b, "band_min_abs_b"), _deg(band_max_abs_b, "band_max_abs_b")
    prior_min = _deg(min_prior_separation, "min_prior_separation")
    sep_min = _deg(min_pool_separation, "min_pool_separation")
    ids = [str(cone["cone_id"]) for cone in cones]
    if len(set(ids)) != len(ids):
        raise SchemaValidationError("duplicate cone id in the candidate pool")
    centres = SkyCoord(
        ra=[float(cone["ra_deg"]) for cone in cones] * u.deg,
        dec=[float(cone["dec_deg"]) for cone in cones] * u.deg,
        frame="icrs",
    )
    latitudes = np.atleast_1d(centres.galactic.b.deg)
    avoided = [
        (name, SkyCoord(l=al * u.deg, b=ab * u.deg, frame="galactic"), ar)
        for name, al, ab, ar in AVOID_FIELDS
    ]
    nearest: dict[str, float] = {prior.name: math.inf for prior in priors}
    min_edge, max_edge = math.inf, -math.inf
    for index, (cid, cone) in enumerate(zip(ids, cones, strict=True)):
        centre = centres[index]
        radius = float(cone["radius_deg"])
        abs_b = abs(float(latitudes[index]))
        if not (abs_b - radius > lo and abs_b + radius < hi):
            raise SchemaValidationError(
                f"cone {cid} is not wholly inside {lo:g} deg < |b| < {hi:g} deg "
                f"(|b| = {abs_b:.4f} deg, radius {radius:g} deg)"
            )
        min_edge, max_edge = min(min_edge, abs_b - radius), max(max_edge, abs_b + radius)
        for name, field, ar in avoided:
            away = float(centre.separation(field).deg)
            if away < ar + radius:
                raise SchemaValidationError(f"cone {cid} overlaps the excluded field {name}")
        for prior in priors:
            limit = max(prior_min, radius + _deg(prior.radius, "prior radius"))
            sep = float(centre.separation(prior.centres).deg.min())
            if sep < limit:
                raise LeakageError(
                    f"cone {cid} lies {sep:.3f} deg from a locked {prior.name} patch centre "
                    f"(< {limit:g} deg)"
                )
            nearest[prior.name] = min(nearest[prior.name], sep)
    mutual = math.inf
    for i in range(len(ids) - 1):
        seps = np.atleast_1d(centres[i].separation(centres[i + 1 :]).deg)
        j = int(np.argmin(seps))
        if float(seps[j]) < sep_min:
            raise SchemaValidationError(
                f"cones {ids[i]} and {ids[i + 1 + j]} are {float(seps[j]):.3f} deg apart "
                f"(< {sep_min:g} deg)"
            )
        mutual = min(mutual, float(seps[j]))
    return {
        "n_cones": len(ids),
        "band_abs_b_deg": [lo, hi],
        "min_cone_edge_abs_b_deg": None if math.isinf(min_edge) else min_edge,
        "max_cone_edge_abs_b_deg": None if math.isinf(max_edge) else max_edge,
        "min_pool_separation_required_deg": sep_min,
        "min_pool_separation_deg": None if math.isinf(mutual) else mutual,
        "min_prior_separation_required_deg": prior_min,
        "n_prior_patches": {prior.name: len(prior.patch_ids) for prior in priors},
        "min_prior_separation_deg": {
            name: (None if math.isinf(value) else value) for name, value in nearest.items()
        },
        "avoided_fields": [name for name, *_ in AVOID_FIELDS],
    }
