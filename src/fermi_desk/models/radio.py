"""Breakthrough Listen narrowband forward model (flat vs. distance-scaled EIRP).

Sensitivity follows Enriquez et al. 2017 (arXiv:1709.03491) Sec. 5.1. For a
transmitter narrower than one spectrometer channel, the minimum detectable
*flux* (W m^-2) is

    F_min = (S/N)_min * SEFD * sqrt(delta_nu / (n_pol * tau_obs)),

equivalently their S_min = 17 Jy quoted for a delta_nu_t = 1 Hz transmitter. The
minimum detectable EIRP at distance d is EIRP_min = 4 pi d^2 F_min.

Off-axis stars (v0.2.1). A star at angular offset theta from the beam centre is seen
through the Gaussian primary beam B(theta) = exp(-4 ln2 (theta / FWHM)^2), so

    EIRP_min(d, theta) = 4 pi d^2 F_min / B(theta),

with B(0) = 1 (the on-axis formula, bit for bit) and B(FWHM / 2) = 1/2. Background-field
stars inside the primary beams are carried as compact shells (``BackgroundShells``):
per-pointing counts on a (distance, EIRP_min) grid. This module never touches expansion
physics: reach probabilities are passed in by ``inference/engine.py``.

Spatial-correlation assumption for merged primary + background evaluations
(``SHELL_CORRELATION_ASSUMPTION``): the primaries keep the exact correlated Monte Carlo;
the shells use the independent product of marginal conditional-reach probabilities.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import astropy.units as u
import numpy as np
from scipy.special import ndtr

from fermi_desk.errors import UnitValidationError

RadioMode = Literal["flat_probability", "distance_scaled_eirp", "fixed_power_eirp"]
RADIO_MODES: tuple[str, ...] = ("flat_probability", "distance_scaled_eirp", "fixed_power_eirp")
RecoveryKind = Literal["ideal_radiometer", "stratified_injection_recovery"]
# GBT L-band primary-beam FWHM (Wlodarczyk-Sroka, Garrett & Siemion 2020, Sec. 2).
GBT_LBAND_BEAM_FWHM = 8.4 * u.arcmin
SHELL_CORRELATION_ASSUMPTION = (
    "primary targets: exact correlated Monte Carlo over shared settlement fronts; "
    "background shells: independent product of marginal conditional-reach probabilities, "
    "prod_cells (1 - p_c q_c)^N_c, multiplied onto the primary term. Reach indicators of a "
    "Poisson-Boolean front model are positively associated (Harris-FKG), so this product is "
    "a LOWER bound on the true P(no detection | H): it can only overstate how strongly the "
    "null disfavours a hypothesis, never understate it. The Frechet upper bound "
    "min_c (1 - p_c q_c), valid under any dependence, is reported beside it; the exact value "
    "lies between the two. The sign of the effect on a Bayes factor between two hypotheses "
    "is not determined by the bound."
)


@dataclass(frozen=True)
class Radiometer:
    sefd: u.Quantity
    snr_threshold: float
    channel_bandwidth: u.Quantity
    integration_time: u.Quantity
    n_pol: int

    def __post_init__(self) -> None:
        for name, unit in (("sefd", u.Jy), ("channel_bandwidth", u.Hz), ("integration_time", u.s)):
            q = getattr(self, name)
            if not isinstance(q, u.Quantity) or not q.unit.is_equivalent(unit):
                raise UnitValidationError(f"Radiometer.{name} must be convertible to {unit}")


def min_detectable_flux(rad: Radiometer) -> u.Quantity:
    """Narrowband minimum detectable flux in W m^-2."""
    root = np.sqrt(rad.channel_bandwidth / (rad.n_pol * rad.integration_time))
    return (rad.snr_threshold * rad.sefd * root).to(u.W / u.m**2)


def min_detectable_eirp(distance: u.Quantity, f_min: u.Quantity) -> u.Quantity:
    """EIRP_min = 4 pi d^2 F_min, in watts.

    Physical distances MUST be finite and strictly positive before squaring: a
    negative distance (such as a negative-redshift Hubble-law artifact) would
    otherwise square silently to a positive EIRP.
    """
    if not isinstance(distance, u.Quantity) or not distance.unit.is_equivalent(u.pc):
        raise UnitValidationError("distance must be a length Quantity")
    if not isinstance(f_min, u.Quantity) or not f_min.unit.is_equivalent(u.W / u.m**2):
        raise UnitValidationError("f_min must be a flux Quantity (convertible to W / m^2)")
    d_pc = np.asarray(distance.to_value(u.pc), dtype=float)
    if np.size(d_pc) and not np.all(np.isfinite(d_pc) & (d_pc > 0.0)):
        raise UnitValidationError(
            "distance must be finite and strictly positive (> 0 pc) before squaring in EIRP_min"
        )
    f_val = np.asarray(f_min.to_value(u.W / u.m**2), dtype=float)
    if not np.all(np.isfinite(f_val) & (f_val > 0.0)):
        raise UnitValidationError("f_min must be finite and strictly positive")
    return (4.0 * np.pi * distance**2 * f_min).to(u.W)


def _angle(q: object, name: str) -> u.Quantity:
    if not isinstance(q, u.Quantity) or not q.unit.is_equivalent(u.arcmin):
        raise UnitValidationError(f"{name} must be an angle Quantity (e.g. astropy.units.arcmin)")
    return q


def beam_response(theta: u.Quantity, fwhm: u.Quantity = GBT_LBAND_BEAM_FWHM) -> np.ndarray:
    """Gaussian primary-beam power response B(theta) = exp(-4 ln2 (theta / FWHM)^2).

    Evaluated as ``2 ** (-4 (theta / FWHM)^2)``, the same function, so that B(0) == 1.0
    and B(FWHM / 2) == 0.5 hold exactly in floating point. ``theta`` is the angular
    offset from the beam centre (>= 0); the default FWHM is the GBT L-band 8.4 arcmin.
    """
    theta, fwhm = _angle(theta, "theta"), _angle(fwhm, "fwhm")
    ratio = np.asarray((theta / fwhm).to_value(u.dimensionless_unscaled), float)
    if not np.all(np.isfinite(ratio)) or np.any(ratio < 0) or not fwhm.value > 0:
        raise ValueError("beam_response needs finite theta >= 0 and fwhm > 0")
    return np.power(2.0, -4.0 * ratio**2)


def min_detectable_eirp_off_axis(
    distance: u.Quantity,
    theta: u.Quantity,
    f_min: u.Quantity,
    fwhm: u.Quantity = GBT_LBAND_BEAM_FWHM,
) -> u.Quantity:
    """EIRP_min(d, theta) = 4 pi d^2 F_min / B(theta), in watts.

    ``theta = 0`` reproduces :func:`min_detectable_eirp` bit for bit (division by 1.0).
    """
    return (min_detectable_eirp(distance, f_min) / beam_response(theta, fwhm)).to(u.W)


@dataclass(frozen=True)
class LogNormalEIRP:
    """Transmitter luminosity function: log10(EIRP / W) ~ Normal(log10(median), sigma_dex)."""

    median: u.Quantity
    sigma_dex: float

    def __post_init__(self) -> None:
        if not isinstance(self.median, u.Quantity) or not self.median.unit.is_equivalent(u.W):
            raise UnitValidationError("LogNormalEIRP.median must be a power Quantity")
        if self.sigma_dex <= 0:
            raise ValueError("sigma_dex must be positive")

    def survival(self, eirp_min: u.Quantity) -> np.ndarray:
        """P(EIRP >= eirp_min)."""
        x = np.log10(eirp_min.to_value(u.W)) - np.log10(self.median.to_value(u.W))
        return ndtr(-x / self.sigma_dex)


# -------------------------------------------- fixed-power EIRP & recovery (v0.4.0a)
@dataclass(frozen=True)
class RecoveryEfficiency:
    """Per-target recovery efficiency interval ``(lo, point, hi)`` in ``[0, 1]``."""

    lo: np.ndarray
    point: np.ndarray
    hi: np.ndarray

    def __post_init__(self) -> None:
        lo = np.asarray(self.lo, dtype=float).reshape(-1)
        pt = np.asarray(self.point, dtype=float).reshape(-1)
        hi = np.asarray(self.hi, dtype=float).reshape(-1)
        if not (lo.size == pt.size == hi.size):
            raise ValueError("RecoveryEfficiency arrays must have equal length")
        if lo.size and (
            not np.all(np.isfinite(lo) & np.isfinite(pt) & np.isfinite(hi))
            or np.any((lo < 0.0) | (hi > 1.0) | (lo > pt + 1e-15) | (pt > hi + 1e-15))
        ):
            raise ValueError("RecoveryEfficiency requires 0 <= lo <= point <= hi <= 1")
        object.__setattr__(self, "lo", lo)
        object.__setattr__(self, "point", pt)
        object.__setattr__(self, "hi", hi)


UNOBSERVED_STRATUM = "unobserved"


@dataclass(frozen=True)
class StratifiedRecoveryBin:
    """One pure stratified injection-recovery cell ``[lo, point, hi]`` in ``[0, 1]``."""

    stratum_id: str
    hi_noise_tier: str
    eirp_ratio_bin_lo: float
    eirp_ratio_bin_hi: float
    lo: float
    point: float
    hi: float
    off_axis_theta_arcmin_range: tuple[float, float] | None = None

    def __post_init__(self) -> None:
        if self.stratum_id == UNOBSERVED_STRATUM or self.hi_noise_tier == UNOBSERVED_STRATUM:
            raise ValueError(
                f"{UNOBSERVED_STRATUM!r} is a reserved target_stratum label and cannot be a "
                "StratifiedRecoveryBin stratum_id or hi_noise_tier"
            )
        nums = (
            self.eirp_ratio_bin_lo,
            self.eirp_ratio_bin_hi,
            self.lo,
            self.point,
            self.hi,
        )
        if not all(math.isfinite(x) for x in nums):
            raise ValueError(f"StratifiedRecoveryBin {self.stratum_id!r} requires finite numbers")
        if not (0.0 <= self.eirp_ratio_bin_lo < self.eirp_ratio_bin_hi):
            raise ValueError(
                f"StratifiedRecoveryBin {self.stratum_id!r} requires 0 <= bin_lo < bin_hi"
            )
        if not (
            0.0 <= self.lo <= self.point + 1e-15
            and self.point <= self.hi + 1e-15
            and self.hi <= 1.0
        ):
            raise ValueError(
                f"StratifiedRecoveryBin {self.stratum_id!r} requires 0 <= lo <= point <= hi <= 1"
            )
        if self.off_axis_theta_arcmin_range is not None:
            t_lo, t_hi = self.off_axis_theta_arcmin_range
            if not (math.isfinite(t_lo) and math.isfinite(t_hi) and 0.0 <= t_lo <= t_hi):
                raise ValueError(
                    f"StratifiedRecoveryBin {self.stratum_id!r} invalid off-axis theta range"
                )


@dataclass(frozen=True)
class RecoveryModel:
    """Pure micro-layer recovery interface for ``fixed_power_eirp`` (AGENTS.md law 6).

    Supports two recovery modes:

    - ``ideal_radiometer``: analytical step function at ``beacon_eirp >= EIRP_min``. Always
      tagged ``illustrative_calibration`` and held out of ``verified_channels_only``.
    - ``stratified_injection_recovery``: empirical lookup over ``(eirp / eirp_min, stratum)``
      cells with exact 95% Clopper-Pearson bounds ``(lo, point, hi)``. Primaries-only runs
      are verified-eligible iff ``data_tier == 'reproduced_archive'``, ``source_sha256`` is
      set, ``frozen_before_injections`` is true, and ``signal_class_sha256`` matches the mark;
      merged background runs additionally require ``off_axis_recovery_verified``.
    """

    kind: RecoveryKind
    data_tier: str
    source_sha256: str | None
    signal_class_sha256: str
    frozen_before_injections: bool = False
    off_axis_recovery_verified: bool = False
    strata: tuple[StratifiedRecoveryBin, ...] = ()
    target_stratum: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in ("ideal_radiometer", "stratified_injection_recovery"):
            raise ValueError(f"Unsupported recovery model kind: {self.kind!r}")
        if not self.signal_class_sha256:
            raise ValueError("RecoveryModel.signal_class_sha256 must be non-empty")
        strata = tuple(self.strata)
        target_stratum = tuple(self.target_stratum)
        object.__setattr__(self, "strata", strata)
        object.__setattr__(self, "target_stratum", target_stratum)
        if self.kind == "stratified_injection_recovery":
            if not strata:
                raise ValueError(
                    "stratified_injection_recovery requires at least one StratifiedRecoveryBin"
                )
            ids = [s.stratum_id for s in strata]
            if len(ids) != len(set(ids)):
                raise ValueError("StratifiedRecoveryBin stratum_id values must be unique")
            by_tier: dict[str, list[StratifiedRecoveryBin]] = {}
            for s in strata:
                by_tier.setdefault(s.hi_noise_tier, []).append(s)
            for tier_name, group in by_tier.items():
                ordered = sorted(group, key=lambda b: (b.eirp_ratio_bin_lo, b.eirp_ratio_bin_hi))
                for a, b in itertools.pairwise(ordered):
                    if a.eirp_ratio_bin_hi > b.eirp_ratio_bin_lo + 1e-12:
                        raise ValueError(
                            f"Overlapping eirp_ratio bins in hi_noise_tier {tier_name!r}: "
                            f"{a.stratum_id} and {b.stratum_id}"
                        )
            valid_labels = set(by_tier) | set(ids) | {UNOBSERVED_STRATUM}
            if target_stratum:
                unknown = sorted({lbl for lbl in target_stratum if lbl not in valid_labels})
                if unknown:
                    raise ValueError(f"target_stratum contains unknown stratum(s): {unknown[:5]}")
            if self.off_axis_recovery_verified and not any(
                s.off_axis_theta_arcmin_range is not None and s.off_axis_theta_arcmin_range[1] > 0.0
                for s in strata
            ):
                raise ValueError(
                    "off_axis_recovery_verified=True requires validated off-axis (theta > 0) strata"
                )

    @property
    def is_verified_eligible(self) -> bool:
        """True iff backed by a blinded ``reproduced_archive`` recovery artifact (primaries)."""
        return (
            self.kind == "stratified_injection_recovery"
            and self.data_tier == "reproduced_archive"
            and self.source_sha256 is not None
            and self.frozen_before_injections
        )

    @property
    def is_merged_verified_eligible(self) -> bool:
        """True iff primaries are verified-eligible AND off-axis recovery is verified."""
        return self.is_verified_eligible and self.off_axis_recovery_verified

    def matches_signal_class(self, mark_signal_class_sha256: str) -> bool:
        """True iff this recovery model covers the mark's exact signal class."""
        return self.signal_class_sha256 == mark_signal_class_sha256

    def _lookup_one(
        self,
        ratio: float,
        label: str,
        by_tier: dict[str, list[StratifiedRecoveryBin]],
        by_id: dict[str, StratifiedRecoveryBin],
    ) -> tuple[float, float, float]:
        if label == UNOBSERVED_STRATUM:
            return (0.0, 0.0, 0.0)
        if label in by_tier:
            bins = by_tier[label]
            if ratio < bins[0].eirp_ratio_bin_lo:
                return (0.0, 0.0, 0.0)
            for idx, b in enumerate(bins):
                is_last = idx == len(bins) - 1
                if b.eirp_ratio_bin_lo <= ratio < b.eirp_ratio_bin_hi or (
                    is_last and ratio == b.eirp_ratio_bin_hi
                ):
                    return (b.lo, b.point, b.hi)
            raise ValueError(
                f"Missing recovery stratum bin for hi_noise_tier={label!r} at "
                f"eirp_ratio={ratio:.4g}"
            )
        if label in by_id:
            b = by_id[label]
            if ratio < b.eirp_ratio_bin_lo:
                return (0.0, 0.0, 0.0)
            if b.eirp_ratio_bin_lo <= ratio <= b.eirp_ratio_bin_hi:
                return (b.lo, b.point, b.hi)
            raise ValueError(
                f"eirp_ratio={ratio:.4g} outside stratum {label!r} bin "
                f"[{b.eirp_ratio_bin_lo:.4g}, {b.eirp_ratio_bin_hi:.4g}]"
            )
        raise ValueError(f"Missing recovery stratum {label!r}")

    def efficiency(
        self,
        eirp: u.Quantity,
        eirp_min: u.Quantity,
        stratum: np.ndarray | Sequence[str] | None = None,
    ) -> RecoveryEfficiency:
        """Return ``RecoveryEfficiency(lo, point, hi)`` for each target's ``eirp_min``."""
        if not isinstance(eirp, u.Quantity) or not eirp.unit.is_equivalent(u.W):
            raise UnitValidationError("eirp must be a power Quantity (convertible to W)")
        if not isinstance(eirp_min, u.Quantity) or not eirp_min.unit.is_equivalent(u.W):
            raise UnitValidationError("eirp_min must be a power Quantity (convertible to W)")
        p_w = float(np.asarray(eirp.to_value(u.W), dtype=float).item())
        if not math.isfinite(p_w):
            raise UnitValidationError("eirp must be finite")
        emin_w = np.atleast_1d(np.asarray(eirp_min.to_value(u.W), dtype=float))
        if emin_w.size and not np.all(np.isfinite(emin_w) & (emin_w > 0.0)):
            raise UnitValidationError("eirp_min must be finite and strictly positive")
        if stratum is not None and len(stratum) != emin_w.size:
            raise ValueError("stratum must match length of eirp_min")
        if p_w <= 0.0:
            zeros = np.zeros(emin_w.size, dtype=float)
            return RecoveryEfficiency(lo=zeros, point=zeros, hi=zeros)
        if self.kind == "ideal_radiometer":
            det = (p_w >= emin_w).astype(float)
            return RecoveryEfficiency(lo=det, point=det, hi=det)

        labels = [str(x) for x in stratum] if stratum is not None else list(self.target_stratum)
        if len(labels) != emin_w.size:
            raise ValueError(
                "stratified_injection_recovery requires target_stratum matching eirp_min length "
                f"(got {len(labels)} labels for {emin_w.size} targets)"
            )
        by_tier: dict[str, list[StratifiedRecoveryBin]] = {}
        for s in self.strata:
            by_tier.setdefault(s.hi_noise_tier, []).append(s)
        for group in by_tier.values():
            group.sort(key=lambda b: (b.eirp_ratio_bin_lo, b.eirp_ratio_bin_hi))
        by_id = {s.stratum_id: s for s in self.strata}
        ratios = p_w / emin_w
        lo = np.empty(emin_w.size, dtype=float)
        pt = np.empty(emin_w.size, dtype=float)
        hi = np.empty(emin_w.size, dtype=float)
        for j in range(emin_w.size):
            l_j, p_j, h_j = self._lookup_one(float(ratios[j]), labels[j], by_tier, by_id)
            lo[j], pt[j], hi[j] = l_j, p_j, h_j
        return RecoveryEfficiency(lo=lo, point=pt, hi=hi)

    def shell_efficiency(
        self, eirp: u.Quantity, shells: BackgroundShells
    ) -> tuple[RecoveryEfficiency, int]:
        """Exact interval recovery efficiency over ``BackgroundShells`` EIRP bins.

        Each shell bin ``k`` covers ``[10^(lo + k*dex), 10^(lo + (k+1)*dex))``.
        Marks landing on a bin edge (``1e13``, ``1e15``, ``1e17 W`` on the 0.05 dex grid)
        have zero straddling cells; a mark landing strictly inside a bin produces
        ``lo = 0, hi = 1`` for that cell so the interval bound remains exact.
        """
        if not isinstance(eirp, u.Quantity) or not eirp.unit.is_equivalent(u.W):
            raise UnitValidationError("eirp must be a power Quantity (convertible to W)")
        p_w = float(np.asarray(eirp.to_value(u.W), dtype=float).item())
        if not math.isfinite(p_w):
            raise UnitValidationError("eirp must be finite")
        if shells.n_cells == 0:
            empty = np.zeros(0, dtype=float)
            return RecoveryEfficiency(empty, empty, empty), 0
        if p_w <= 0.0:
            zeros = np.zeros(shells.n_cells, dtype=float)
            return RecoveryEfficiency(zeros, zeros, zeros), 0
        lp = math.log10(p_w)
        b = shells.binning
        k = shells.eirp_min_bin.astype(float)
        log_lo = b.eirp_log10_w_min + k * b.eirp_bin_dex
        log_hi = b.eirp_log10_w_min + (k + 1.0) * b.eirp_bin_dex
        log_mid = 0.5 * (log_lo + log_hi)
        tol = 1e-12
        fully_below = lp >= log_hi - tol
        fully_above = lp <= log_lo + tol
        straddling = ~(fully_below | fully_above)
        if self.kind == "ideal_radiometer":
            lo = fully_below.astype(float)
            hi = (~fully_above).astype(float)
            point = np.where(
                fully_below, 1.0, np.where(fully_above, 0.0, (lp >= log_mid).astype(float))
            )
            return RecoveryEfficiency(lo=lo, point=point, hi=hi), int(np.sum(straddling))

        # Stratified shell envelope: evaluate each cell's [ratio_lo, ratio_hi] across the
        # applicable strata (off-axis strata when off_axis_recovery_verified, else all strata).
        pool = (
            [
                s
                for s in self.strata
                if s.off_axis_theta_arcmin_range is not None
                and s.off_axis_theta_arcmin_range[1] > 0.0
            ]
            if self.off_axis_recovery_verified
            else list(self.strata)
        )
        if not pool:
            pool = list(self.strata)
        by_tier: dict[str, list[StratifiedRecoveryBin]] = {}
        for s in pool:
            by_tier.setdefault(s.hi_noise_tier, []).append(s)
        for group in by_tier.values():
            group.sort(key=lambda x: (x.eirp_ratio_bin_lo, x.eirp_ratio_bin_hi))

        ratio_lo = p_w / (10.0**log_hi)
        ratio_hi = p_w / (10.0**log_lo)
        ratio_mid = p_w / (10.0**log_mid)
        n = shells.n_cells
        lo_arr = np.empty(n, dtype=float)
        pt_arr = np.empty(n, dtype=float)
        hi_arr = np.empty(n, dtype=float)
        for c in range(n):
            r_lo, r_mid, r_hi = float(ratio_lo[c]), float(ratio_mid[c]), float(ratio_hi[c])
            cell_lo = 1.0
            cell_hi = 0.0
            pts: list[float] = []
            for bins in by_tier.values():
                min_edge = bins[0].eirp_ratio_bin_lo
                if r_hi < min_edge:
                    cell_lo = min(cell_lo, 0.0)
                    pts.append(0.0)
                    continue
                if r_lo < min_edge:
                    cell_lo = min(cell_lo, 0.0)
                matched = [
                    x for x in bins if x.eirp_ratio_bin_hi > r_lo and x.eirp_ratio_bin_lo <= r_hi
                ]
                if not matched:
                    raise ValueError(
                        f"Missing recovery stratum bin covering shell eirp_ratio "
                        f"[{r_lo:.4g}, {r_hi:.4g}]"
                    )
                cell_lo = min(cell_lo, *(x.lo for x in matched))
                cell_hi = max(cell_hi, *(x.hi for x in matched))
                mid_hit = next(
                    (
                        x
                        for idx, x in enumerate(bins)
                        if x.eirp_ratio_bin_lo <= r_mid < x.eirp_ratio_bin_hi
                        or (idx == len(bins) - 1 and r_mid == x.eirp_ratio_bin_hi)
                    ),
                    None,
                )
                pts.append(0.0 if mid_hit is None else mid_hit.point)
            pt_val = float(np.mean(pts)) if pts else 0.0
            lo_arr[c] = min(cell_lo, cell_hi)
            hi_arr[c] = max(cell_lo, cell_hi)
            pt_arr[c] = float(np.clip(pt_val, lo_arr[c], hi_arr[c]))
        return RecoveryEfficiency(lo=lo_arr, point=pt_arr, hi=hi_arr), int(np.sum(straddling))

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "data_tier": self.data_tier,
            "source_sha256": self.source_sha256,
            "signal_class_sha256": self.signal_class_sha256,
            "verified_eligible": self.is_verified_eligible,
            "off_axis_recovery_verified": self.off_axis_recovery_verified,
            "merged_verified_eligible": self.is_merged_verified_eligible,
        }


def ideal_radiometer_recovery(signal_class_sha256: str) -> RecoveryModel:
    """Analytical step-function recovery baseline (always ``illustrative_calibration``)."""
    return RecoveryModel(
        kind="ideal_radiometer",
        data_tier="illustrative_calibration",
        source_sha256=None,
        signal_class_sha256=signal_class_sha256,
        frozen_before_injections=False,
        off_axis_recovery_verified=False,
    )


def stratified_injection_recovery(
    *,
    data_tier: str,
    source_sha256: str | None,
    signal_class_sha256: str,
    frozen_before_injections: bool,
    strata: Sequence[StratifiedRecoveryBin],
    target_stratum: Sequence[str],
    off_axis_recovery_verified: bool = False,
) -> RecoveryModel:
    """Construct a pure stratified injection-recovery model from verified strata."""
    return RecoveryModel(
        kind="stratified_injection_recovery",
        data_tier=data_tier,
        source_sha256=source_sha256,
        signal_class_sha256=signal_class_sha256,
        frozen_before_injections=frozen_before_injections,
        off_axis_recovery_verified=off_axis_recovery_verified,
        strata=tuple(strata),
        target_stratum=tuple(target_stratum),
    )


def fixed_power_detection_bounds(
    p_radio: float,
    distances: u.Quantity,
    radiometer: Radiometer,
    beacon_eirp: u.Quantity,
    recovery: RecoveryModel,
    stratum: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per-target ``(p_lo, p_point, p_hi)`` detection probabilities given reached."""
    if not 0.0 <= p_radio <= 1.0:
        raise ValueError("p_radio must be in [0, 1]")
    eirp_min = min_detectable_eirp(np.atleast_1d(distances), min_detectable_flux(radiometer))
    eff = recovery.efficiency(beacon_eirp, eirp_min, stratum=stratum)
    pr = float(p_radio)
    return pr * eff.lo, pr * eff.point, pr * eff.hi


def detection_probabilities(
    mode: str,
    p_radio: float,
    distances: u.Quantity,
    radiometer: Radiometer | None = None,
    luminosity_function: LogNormalEIRP | None = None,
    *,
    beacon_eirp: u.Quantity | None = None,
    recovery: RecoveryModel | None = None,
) -> np.ndarray:
    """Per-target probability that a *reached* system is detected.

    ``flat_probability``: p_i = p_radio.
    ``distance_scaled_eirp``: p_i = p_radio * P(EIRP >= 4 pi d_i^2 F_min).
    ``fixed_power_eirp``: p_i = p_radio * eps_i(beacon_eirp, EIRP_min(d_i)).
    """
    if not 0.0 <= p_radio <= 1.0:
        raise ValueError("p_radio must be in [0, 1]")
    if not isinstance(distances, u.Quantity) or not distances.unit.is_equivalent(u.pc):
        raise UnitValidationError("distances must be a length Quantity")
    n = int(np.size(distances))
    if mode == "flat_probability":
        return np.full(n, float(p_radio))
    if mode == "distance_scaled_eirp":
        if radiometer is None or luminosity_function is None:
            raise ValueError("distance_scaled_eirp needs a radiometer and luminosity function")
        eirp = min_detectable_eirp(np.atleast_1d(distances), min_detectable_flux(radiometer))
        return float(p_radio) * luminosity_function.survival(eirp)
    if mode == "fixed_power_eirp":
        if radiometer is None or beacon_eirp is None or recovery is None:
            raise ValueError("fixed_power_eirp needs a radiometer, beacon_eirp, and recovery model")
        _, p_point, _ = fixed_power_detection_bounds(
            p_radio, distances, radiometer, beacon_eirp, recovery
        )
        return p_point
    raise ValueError(f"radio mode must be one of {RADIO_MODES}, got {mode!r}")


@dataclass(frozen=True)
class AnalyticBounds:
    """Bounds on P(no detections) from marginal reach probabilities q_i.

    * ``independent``: prod(1 - p_i q_i). Reach indicators of a Poisson-Boolean
      model are increasing in the point configuration, so by Harris-FKG this is a
      LOWER bound on the exact value under the model's positive correlation.
    * ``markov``: max(0, 1 - sum p_i q_i), the Frechet/Markov lower bound valid
      under ANY dependence.
    * ``frechet_upper``: min_i (1 - p_i q_i), valid under any dependence.
    """

    independent: float
    markov: float
    frechet_upper: float
    expected_detections: float


def zero_detection_bounds(p_detect: np.ndarray, q_reach: np.ndarray) -> AnalyticBounds:
    pq = np.asarray(p_detect, float) * np.asarray(q_reach, float)
    exp_det = float(pq.sum())
    return AnalyticBounds(
        independent=float(np.exp(np.sum(np.log1p(-pq)))) if pq.size else 1.0,
        markov=float(max(0.0, 1.0 - exp_det)),
        frechet_upper=float(np.min(1.0 - pq)) if pq.size else 1.0,
        expected_detections=exp_det,
    )


@dataclass(frozen=True)
class NullInterval:
    """Distribution-free bounds on ``P(D_0 | H)`` under arbitrary target dependence.

    Given per-target detection probability bounds ``l_j <= d_j <= u_j`` (with optional
    multiplicity ``n_j`` for shell cells):

        union_lower   = max(0, 1 - sum_j n_j * u_j)
        frechet_upper = 1 - max_j l_j   (evaluated as min_j (1 - l_j), 1.0 if empty)

    When ``l == u == p * q`` with unit counts, ``union_lower`` and ``frechet_upper``
    reproduce :func:`zero_detection_bounds` ``markov`` and ``frechet_upper`` bit for bit.
    """

    union_lower: float
    frechet_upper: float
    sum_upper: float
    max_lower: float
    is_vacuous: bool


def null_interval_bounds(
    lower: np.ndarray,
    upper: np.ndarray,
    counts: np.ndarray | None = None,
) -> NullInterval:
    """Compute distribution-free bounds ``[max(0, 1 - sum u_j), 1 - max l_j]``."""
    lo = np.asarray(lower, dtype=float).reshape(-1)
    hi = np.asarray(upper, dtype=float).reshape(-1)
    if lo.size != hi.size:
        raise ValueError("lower and upper must have equal length")
    if lo.size and (
        not np.all(np.isfinite(lo) & np.isfinite(hi))
        or np.any((lo < 0.0) | (hi > 1.0) | (lo > hi + 1e-15))
    ):
        raise ValueError("lower and upper must be finite with 0 <= lower <= upper <= 1")
    if counts is None:
        w = np.ones(lo.size, dtype=float)
    else:
        w = np.asarray(counts, dtype=float).reshape(-1)
        if w.size != lo.size:
            raise ValueError("counts must have the same length as lower and upper")
        if w.size and (not np.all(np.isfinite(w)) or np.any(w < 0.0)):
            raise ValueError("counts must be finite and non-negative")
    active = w > 0.0
    if not np.any(active):
        return NullInterval(
            union_lower=1.0,
            frechet_upper=1.0,
            sum_upper=0.0,
            max_lower=0.0,
            is_vacuous=False,
        )
    sum_u = float(np.sum(w[active] * hi[active]))
    lo_act = lo[active]
    union_lo = float(max(0.0, 1.0 - sum_u))
    frechet_hi = float(np.min(1.0 - lo_act))
    return NullInterval(
        union_lower=union_lo,
        frechet_upper=frechet_hi,
        sum_upper=sum_u,
        max_lower=float(np.max(lo_act)),
        is_vacuous=bool(union_lo == 0.0),
    )


# ------------------------------------------------ background-field shells (v0.2.1)
@dataclass(frozen=True)
class ShellBinning:
    """Global log grids of the background shells: distance [pc] and EIRP_min [W].

    Bin ``k`` covers ``[10^(min + k dex), 10^(min + (k + 1) dex))``; its representative is
    the geometric centre. Values outside the grid raise (never clipped silently).
    """

    distance_bin_dex: float = 0.05
    distance_log10_pc_min: float = 0.0
    n_distance_bins: int = 81  # 1 pc .. 10^4.05 pc (the 10 kpc cut sits inside the last bin)
    eirp_bin_dex: float = 0.05
    eirp_log10_w_min: float = 8.0
    n_eirp_bins: int = 240  # 1e8 W .. 1e20 W

    def __post_init__(self) -> None:
        if not (self.distance_bin_dex > 0 and self.eirp_bin_dex > 0):
            raise ValueError("shell bin widths must be positive")
        if self.n_distance_bins < 1 or self.n_eirp_bins < 1:
            raise ValueError("shell grids need at least one bin")

    @staticmethod
    def _index(values: np.ndarray, lo: float, dex: float, n: int, what: str) -> np.ndarray:
        if not np.all(np.isfinite(values) & (values > 0)):
            raise ValueError(f"{what} must be finite and positive")
        idx = np.floor((np.log10(values) - lo) / dex).astype(np.int64)
        if np.any((idx < 0) | (idx >= n)):
            raise ValueError(
                f"{what} outside the shell grid [1e{lo:g}, 1e{lo + n * dex:g}) "
                f"(got {values.min():.6g} .. {values.max():.6g})"
            )
        return idx

    def distance_bin(self, distance: u.Quantity) -> np.ndarray:
        if not isinstance(distance, u.Quantity) or not distance.unit.is_equivalent(u.pc):
            raise UnitValidationError("distance must be a length Quantity")
        return self._index(
            np.atleast_1d(distance.to_value(u.pc)),
            self.distance_log10_pc_min,
            self.distance_bin_dex,
            self.n_distance_bins,
            "distance [pc]",
        )

    def eirp_bin(self, eirp_min: u.Quantity) -> np.ndarray:
        if not isinstance(eirp_min, u.Quantity) or not eirp_min.unit.is_equivalent(u.W):
            raise UnitValidationError("eirp_min must be a power Quantity")
        return self._index(
            np.atleast_1d(eirp_min.to_value(u.W)),
            self.eirp_log10_w_min,
            self.eirp_bin_dex,
            self.n_eirp_bins,
            "EIRP_min [W]",
        )

    def distance_centre(self, index: np.ndarray) -> u.Quantity:
        k = np.asarray(index, float) + 0.5
        return 10.0 ** (self.distance_log10_pc_min + k * self.distance_bin_dex) * u.pc

    def eirp_centre(self, index: np.ndarray) -> u.Quantity:
        k = np.asarray(index, float) + 0.5
        return 10.0 ** (self.eirp_log10_w_min + k * self.eirp_bin_dex) * u.W

    def as_dict(self) -> dict:
        return {
            "distance_bin_dex": self.distance_bin_dex,
            "distance_log10_pc_min": self.distance_log10_pc_min,
            "n_distance_bins": self.n_distance_bins,
            "eirp_bin_dex": self.eirp_bin_dex,
            "eirp_log10_w_min": self.eirp_log10_w_min,
            "n_eirp_bins": self.n_eirp_bins,
            "representative": "geometric_bin_centre",
        }

    @classmethod
    def from_dict(cls, d: dict) -> ShellBinning:
        if d.get("representative") != "geometric_bin_centre":
            raise ValueError("unsupported shell representative convention")
        return cls(**{k: v for k, v in d.items() if k != "representative"})


DEFAULT_SHELL_BINNING = ShellBinning()


@dataclass(frozen=True)
class BinnedStars:
    """Per-star bins and the sorted sparse cell table of a background star list."""

    cells: np.ndarray  # (n_cells, 4) int64: pointing_index, distance_bin, eirp_min_bin, count
    distance_bin: np.ndarray  # per star
    eirp_min_bin: np.ndarray  # per star
    eirp_min: u.Quantity  # per star, W (exact, unbinned)


def bin_background_stars(
    pointing_index: np.ndarray,
    distance: u.Quantity,
    theta: u.Quantity,
    f_min: u.Quantity,
    binning: ShellBinning = DEFAULT_SHELL_BINNING,
    fwhm: u.Quantity = GBT_LBAND_BEAM_FWHM,
) -> BinnedStars:
    """Bin de-duplicated background stars into per-pointing (distance, EIRP_min) cells.

    Pure and deterministic. Cells are sorted lexicographically by
    ``(pointing_index, distance_bin, eirp_min_bin)``; only non-empty cells are returned.
    """
    pidx = np.asarray(pointing_index, np.int64).reshape(-1)
    n = pidx.size
    if np.size(distance) != n or np.size(theta) != n:
        raise ValueError("pointing_index, distance and theta must have equal length")
    if n == 0:
        empty = np.zeros(0, np.int64)
        return BinnedStars(np.zeros((0, 4), np.int64), empty, empty, np.zeros(0) * u.W)
    if np.any(pidx < 0):
        raise ValueError("pointing_index must be non-negative")
    eirp = min_detectable_eirp_off_axis(np.atleast_1d(distance), np.atleast_1d(theta), f_min, fwhm)
    d_bin, e_bin = binning.distance_bin(np.atleast_1d(distance)), binning.eirp_bin(eirp)
    keys, counts = np.unique(np.column_stack([pidx, d_bin, e_bin]), axis=0, return_counts=True)
    return BinnedStars(np.column_stack([keys, counts]).astype(np.int64), d_bin, e_bin, eirp)


@dataclass(frozen=True)
class BackgroundShells:
    """Background-field stars of one pointing group as compact shells.

    ``pointing_unit_xyz`` holds the Galactic Cartesian unit vector of every beam centre
    (x toward the Galactic centre, z toward the NGP; the same frame as ``TargetTable``).
    Each cell's stars sit at ``unit[pointing] * distance_centre`` with the cell's
    ``eirp_centre``. The stars are already de-duplicated against the primary targets
    (``union_targets_by_pointing``); this container carries no star twice by construction.
    """

    pointing_unit_xyz: np.ndarray
    pointing_index: np.ndarray
    distance_bin: np.ndarray
    eirp_min_bin: np.ndarray
    count: np.ndarray
    binning: ShellBinning
    data_tier: str
    survey_id: str
    source_sha256: str

    def __post_init__(self) -> None:
        unit = np.asarray(self.pointing_unit_xyz, float)
        if unit.ndim != 2 or unit.shape[1] != 3:
            raise ValueError("pointing_unit_xyz must be shaped (n_pointings, 3)")
        if unit.size and not np.allclose(np.linalg.norm(unit, axis=1), 1.0, rtol=0, atol=1e-9):
            raise ValueError("pointing_unit_xyz rows must be unit vectors")
        cols = [
            np.asarray(c, np.int64).reshape(-1)
            for c in (self.pointing_index, self.distance_bin, self.eirp_min_bin, self.count)
        ]
        n = cols[0].size
        if any(c.size != n for c in cols):
            raise ValueError("shell columns must have equal length")
        limits = (len(unit), self.binning.n_distance_bins, self.binning.n_eirp_bins)
        for c, lim in zip(cols[:3], limits, strict=True):
            if n and (c.min() < 0 or c.max() >= lim):
                raise ValueError("shell cell index outside its grid")
        if n and cols[3].min() < 1:
            raise ValueError("shell counts must be >= 1")
        for name, c in zip(
            ("pointing_index", "distance_bin", "eirp_min_bin", "count"), cols, strict=True
        ):
            object.__setattr__(self, name, c)
        object.__setattr__(self, "pointing_unit_xyz", unit)

    @property
    def n_cells(self) -> int:
        return int(self.count.size)

    @property
    def n_stars(self) -> int:
        return int(self.count.sum())

    def cell_distance(self) -> u.Quantity:
        return self.binning.distance_centre(self.distance_bin)

    def cell_eirp_min(self) -> u.Quantity:
        return self.binning.eirp_centre(self.eirp_min_bin)

    def reach_nodes(self) -> tuple[u.Quantity, np.ndarray]:
        """Distinct ``(pointing, distance_bin)`` positions and each cell's node index.

        Reach probabilities depend on position only, so the engine evaluates the expansion
        kernel once per node and shares it across that node's EIRP_min cells.
        """
        nd = self.binning.n_distance_bins
        nodes, inverse = np.unique(
            self.pointing_index * nd + self.distance_bin, return_inverse=True
        )
        p_idx, d_idx = np.divmod(nodes, nd)
        dist = self.binning.distance_centre(d_idx).to_value(u.pc)
        return self.pointing_unit_xyz[p_idx] * dist[:, None] * u.pc, inverse.reshape(-1)


def shell_fixed_power_detection_bounds(
    p_radio: float,
    shells: BackgroundShells,
    beacon_eirp: u.Quantity,
    recovery: RecoveryModel,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """Per-cell ``(p_lo, p_point, p_hi, n_straddling_cells)`` for ``fixed_power_eirp``."""
    if not 0.0 <= p_radio <= 1.0:
        raise ValueError("p_radio must be in [0, 1]")
    eff, n_straddling = recovery.shell_efficiency(beacon_eirp, shells)
    pr = float(p_radio)
    return pr * eff.lo, pr * eff.point, pr * eff.hi, n_straddling


def shell_detection_probabilities(
    mode: str,
    p_radio: float,
    shells: BackgroundShells,
    luminosity_function: LogNormalEIRP | None = None,
    *,
    beacon_eirp: u.Quantity | None = None,
    recovery: RecoveryModel | None = None,
) -> np.ndarray:
    """Per-cell probability that a *reached* background star is detected.

    ``flat_probability``: p_radio for every cell (sensitivity-blind, as for the primaries).
    ``distance_scaled_eirp``: p_radio * P(EIRP >= EIRP_min(d, theta)) at the cell centre,
    where EIRP_min already contains the off-axis beam attenuation.
    ``fixed_power_eirp``: p_radio * eps_c(beacon_eirp, cell EIRP_min bin).
    """
    if not 0.0 <= p_radio <= 1.0:
        raise ValueError("p_radio must be in [0, 1]")
    if mode == "flat_probability":
        return np.full(shells.n_cells, float(p_radio))
    if mode == "distance_scaled_eirp":
        if luminosity_function is None:
            raise ValueError("distance_scaled_eirp needs a luminosity function")
        return float(p_radio) * luminosity_function.survival(shells.cell_eirp_min())
    if mode == "fixed_power_eirp":
        if beacon_eirp is None or recovery is None:
            raise ValueError("fixed_power_eirp needs beacon_eirp and recovery model")
        _, p_point, _, _ = shell_fixed_power_detection_bounds(
            p_radio, shells, beacon_eirp, recovery
        )
        return p_point
    raise ValueError(f"radio mode must be one of {RADIO_MODES}, got {mode!r}")


@dataclass(frozen=True)
class ShellZeroDetection:
    """P(no detection among the shell stars) under the independent-reach assumption.

    ``log_p_zero_independent = sum_c N_c log(1 - p_c q_c)`` is the Harris-FKG LOWER bound
    on the exact log-probability (see ``SHELL_CORRELATION_ASSUMPTION``); ``markov`` and
    ``frechet_upper`` are the dependence-free lower and upper bounds on P itself.
    """

    log_p_zero_independent: float
    markov: float
    frechet_upper: float
    expected_detections: float
    expected_reached: float


def shell_zero_detection(
    p_detect: np.ndarray, q_reach: np.ndarray, counts: np.ndarray
) -> ShellZeroDetection:
    p = np.asarray(p_detect, float).reshape(-1)
    q = np.asarray(q_reach, float).reshape(-1)
    n = np.asarray(counts, float).reshape(-1)
    if not (p.size == q.size == n.size):
        raise ValueError("p_detect, q_reach and counts must have equal length")
    if np.any((p < 0) | (p > 1)) or np.any((q < 0) | (q > 1)) or np.any(n < 0):
        raise ValueError("need probabilities in [0, 1] and non-negative counts")
    pq = p * q
    with np.errstate(divide="ignore"):
        log_p0 = float(np.sum(n * np.log1p(-pq))) if pq.size else 0.0
    exp_det = float(np.sum(n * pq))
    return ShellZeroDetection(
        log_p_zero_independent=log_p0,
        markov=float(max(0.0, 1.0 - exp_det)),
        frechet_upper=float(np.min(1.0 - pq)) if pq.size else 1.0,
        expected_detections=exp_det,
        expected_reached=float(np.sum(n * q)),
    )
