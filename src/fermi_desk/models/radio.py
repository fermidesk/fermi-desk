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

from fermi_desk.errors import SchemaValidationError, UnitValidationError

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


# ----------------------------- Per-beam ledger & multi-survey star union (v0.5.0a)
DEFAULT_DOMAIN_QUARANTINE_MAX_PC = 30_000.0
_EXTRAGALACTIC_CLASSES: frozenset[str] = frozenset(
    {
        "qso",
        "quasar",
        "extragalactic_quasar",
        "agn",
        "galaxy",
        "extragalactic",
        "blazar",
        "seyfert",
        "radio_galaxy",
        "qso_candidate",
    }
)


def _is_extragalactic_class(source_class: str | None) -> bool:
    if not source_class:
        return False
    norm = source_class.strip().lower()
    return norm in _EXTRAGALACTIC_CLASSES or norm.startswith(("qso", "agn", "extragalactic"))


def _angular_separation_arcsec(
    ra1_deg: float, dec1_deg: float, ra2_deg: float, dec2_deg: float
) -> float:
    """Exact great-circle angular separation in arcseconds (Haversine formula)."""
    r1 = math.radians(ra1_deg)
    d1 = math.radians(dec1_deg)
    r2 = math.radians(ra2_deg)
    d2 = math.radians(dec2_deg)
    sin_d = math.sin(0.5 * (d2 - d1))
    sin_r = math.sin(0.5 * (r2 - r1))
    a = min(1.0, max(0.0, sin_d * sin_d + math.cos(d1) * math.cos(d2) * sin_r * sin_r))
    return math.degrees(2.0 * math.asin(math.sqrt(a))) * 3600.0


@dataclass(frozen=True)
class BeamSpec:
    """Pure physical specification of one radio beam / pointing / epoch (v0.5.0-R1)."""

    beam_id: str
    pointing_id: str
    session_id: str | None
    ra_deg: float
    dec_deg: float
    beam_model: Literal["gaussian_fwhm", "tabulated"]
    beam_fwhm: u.Quantity | None
    freq_min: u.Quantity
    freq_max: u.Quantity
    channel_bandwidth: u.Quantity
    integration_time: u.Quantity
    snr_threshold: float
    n_pol: int
    sefd: u.Quantity | None
    minimum_flux_limit: u.Quantity | None
    epoch_utc: str
    recovery_artifact_id: str | None = None
    domain_quarantine: Literal["galactic_stellar", "extragalactic_quarantined"] = "galactic_stellar"

    def __post_init__(self) -> None:
        if not (math.isfinite(self.ra_deg) and 0.0 <= self.ra_deg < 360.0):
            raise SchemaValidationError(f"BeamSpec {self.beam_id!r}: ra_deg outside [0, 360)")
        if not (math.isfinite(self.dec_deg) and -90.0 <= self.dec_deg <= 90.0):
            raise SchemaValidationError(f"BeamSpec {self.beam_id!r}: dec_deg outside [-90, 90]")
        if self.n_pol not in (1, 2):
            raise SchemaValidationError(f"BeamSpec {self.beam_id!r}: n_pol must be 1 or 2")
        if not (math.isfinite(self.snr_threshold) and self.snr_threshold > 0.0):
            raise SchemaValidationError(f"BeamSpec {self.beam_id!r}: snr_threshold must be > 0")
        for name, unit in (
            ("freq_min", u.MHz),
            ("freq_max", u.MHz),
            ("channel_bandwidth", u.Hz),
            ("integration_time", u.s),
        ):
            q = getattr(self, name)
            if not isinstance(q, u.Quantity) or not q.unit.is_equivalent(unit):
                raise UnitValidationError(f"BeamSpec.{name} must be convertible to {unit}")
            if not (math.isfinite(float(q.to_value(unit))) and float(q.to_value(unit)) > 0.0):
                raise SchemaValidationError(f"BeamSpec.{name} must be finite and positive")
        if self.freq_min.to_value(u.MHz) >= self.freq_max.to_value(u.MHz):
            raise SchemaValidationError(f"BeamSpec {self.beam_id!r}: freq_min must be < freq_max")
        if self.beam_model == "gaussian_fwhm":
            if self.beam_fwhm is None:
                raise SchemaValidationError(
                    f"BeamSpec {self.beam_id!r}: beam_fwhm is required for gaussian_fwhm"
                )
            _angle(self.beam_fwhm, "beam_fwhm")
            if not (
                math.isfinite(float(self.beam_fwhm.to_value(u.arcmin)))
                and float(self.beam_fwhm.to_value(u.arcmin)) > 0.0
            ):
                raise SchemaValidationError(f"BeamSpec {self.beam_id!r}: beam_fwhm must be > 0")
        elif self.beam_fwhm is not None:
            _angle(self.beam_fwhm, "beam_fwhm")
        if self.sefd is None and self.minimum_flux_limit is None:
            raise SchemaValidationError(
                f"BeamSpec {self.beam_id!r}: at least one of sefd or minimum_flux_limit is required"
            )
        if self.sefd is not None:
            if not isinstance(self.sefd, u.Quantity) or not self.sefd.unit.is_equivalent(u.Jy):
                raise UnitValidationError("BeamSpec.sefd must be convertible to Jy")
            if not (
                math.isfinite(float(self.sefd.to_value(u.Jy)))
                and float(self.sefd.to_value(u.Jy)) > 0.0
            ):
                raise SchemaValidationError(f"BeamSpec {self.beam_id!r}: sefd must be > 0")
        if self.minimum_flux_limit is not None:
            if not isinstance(
                self.minimum_flux_limit, u.Quantity
            ) or not self.minimum_flux_limit.unit.is_equivalent(u.Jy):
                raise UnitValidationError("BeamSpec.minimum_flux_limit must be convertible to Jy")
            if not (
                math.isfinite(float(self.minimum_flux_limit.to_value(u.Jy)))
                and float(self.minimum_flux_limit.to_value(u.Jy)) > 0.0
            ):
                raise SchemaValidationError(
                    f"BeamSpec {self.beam_id!r}: minimum_flux_limit must be > 0"
                )

    def min_detectable_flux(self) -> u.Quantity:
        """Minimum detectable narrowband flux F_min in W m^-2 (scales as 1 / sqrt(n_pol))."""
        if self.sefd is not None:
            rad = Radiometer(
                sefd=self.sefd,
                snr_threshold=self.snr_threshold,
                channel_bandwidth=self.channel_bandwidth,
                integration_time=self.integration_time,
                n_pol=self.n_pol,
            )
            return min_detectable_flux(rad)
        assert self.minimum_flux_limit is not None
        return (self.minimum_flux_limit * (1.0 * u.Hz)).to(u.W / u.m**2)

    def min_detectable_eirp(
        self, distance: u.Quantity, theta: u.Quantity | None = None
    ) -> u.Quantity:
        """Minimum detectable EIRP (W) at ``distance`` and optional beam offset ``theta``."""
        f_min = self.min_detectable_flux()
        if theta is None:
            return min_detectable_eirp(distance, f_min)
        _angle(theta, "theta")
        th_val = np.asarray(theta.to_value(u.arcmin), dtype=float)
        if np.all(th_val == 0.0):
            return min_detectable_eirp(distance, f_min)
        if self.beam_model != "gaussian_fwhm" or self.beam_fwhm is None:
            raise SchemaValidationError(
                f"BeamSpec {self.beam_id!r}: off-axis theta > 0 requires gaussian_fwhm beam_fwhm"
            )
        return min_detectable_eirp_off_axis(distance, theta, f_min, self.beam_fwhm)


@dataclass(frozen=True)
class TargetObservation:
    """One (star, survey, beam) observation entering cross-survey deduplication."""

    survey_id: str
    pointing_group_id: str
    beam_id: str
    target_name: str
    gaia_dr3_source_id: str | None
    gaia_dr4_source_id: str | None
    ra_deg: float
    dec_deg: float
    distance: u.Quantity
    xyz: u.Quantity
    dist_source: str
    f_min: u.Quantity
    theta: u.Quantity = 0.0 * u.arcmin
    beam_fwhm: u.Quantity | None = None
    session_id: str | None = None
    epoch_utc: str | None = None
    domain_status: Literal["galactic_stellar", "extragalactic_quarantined"] = "galactic_stellar"
    source_class: str = "star"
    stratum: str | None = None
    dr4_distance_pc: float | None = None
    n_pol: int = 2

    def __post_init__(self) -> None:
        if not isinstance(self.distance, u.Quantity) or not self.distance.unit.is_equivalent(u.pc):
            raise UnitValidationError("TargetObservation.distance must be convertible to pc")
        d_pc = float(np.asarray(self.distance.to_value(u.pc), dtype=float).item())
        if not (math.isfinite(d_pc) and d_pc > 0.0):
            raise UnitValidationError(
                f"TargetObservation {self.target_name!r}: distance must be finite and > 0 pc"
            )
        if not isinstance(self.xyz, u.Quantity) or not self.xyz.unit.is_equivalent(u.pc):
            raise UnitValidationError("TargetObservation.xyz must be convertible to pc")
        xyz_arr = np.asarray(self.xyz.to_value(u.pc), dtype=float).reshape(-1)
        if xyz_arr.size != 3 or not np.all(np.isfinite(xyz_arr)):
            raise UnitValidationError("TargetObservation.xyz must be a finite 3-vector in pc")
        if not isinstance(self.f_min, u.Quantity) or not self.f_min.unit.is_equivalent(
            u.W / u.m**2
        ):
            raise UnitValidationError("TargetObservation.f_min must be convertible to W / m^2")
        f_val = float(np.asarray(self.f_min.to_value(u.W / u.m**2), dtype=float).item())
        if not (math.isfinite(f_val) and f_val > 0.0):
            raise UnitValidationError("TargetObservation.f_min must be finite and > 0")
        _angle(self.theta, "theta")
        if self.beam_fwhm is not None:
            _angle(self.beam_fwhm, "beam_fwhm")

    def eirp_min(self) -> u.Quantity:
        """Minimum detectable EIRP (W) for this observation (on-axis or off-axis)."""
        th_val = float(self.theta.to_value(u.arcmin))
        if th_val == 0.0:
            return min_detectable_eirp(self.distance, self.f_min)
        if self.beam_fwhm is None:
            raise SchemaValidationError(
                f"TargetObservation {self.target_name!r}: off-axis theta > 0 requires beam_fwhm"
            )
        return min_detectable_eirp_off_axis(self.distance, self.theta, self.f_min, self.beam_fwhm)


@dataclass(frozen=True)
class BeamLedger:
    """Pure per-beam sensitivity ledger and target observations for one radio survey (v0.5.0-R1)."""

    survey_id: str
    pointing_group_id: str
    data_tier: str
    beams: tuple[BeamSpec, ...]
    observations: tuple[TargetObservation, ...]
    source_sha256: str | None = None
    domain_quarantine_max_pc: float = DEFAULT_DOMAIN_QUARANTINE_MAX_PC
    n_quarantined_extragalactic: int = 0

    def __post_init__(self) -> None:
        beams = tuple(self.beams)
        observations = tuple(self.observations)
        object.__setattr__(self, "beams", beams)
        object.__setattr__(self, "observations", observations)
        beam_ids = [b.beam_id for b in beams]
        if len(beam_ids) != len(set(beam_ids)):
            raise SchemaValidationError(f"BeamLedger {self.survey_id!r}: duplicate beam_id")
        known = set(beam_ids)
        for obs in observations:
            if obs.beam_id not in known:
                raise SchemaValidationError(
                    f"BeamLedger {self.survey_id!r}: observation {obs.target_name!r} references "
                    f"unknown beam_id {obs.beam_id!r}"
                )

    def beam_by_id(self, beam_id: str) -> BeamSpec:
        for b in self.beams:
            if b.beam_id == beam_id:
                return b
        raise KeyError(beam_id)

    def min_detectable_flux_array(self) -> u.Quantity:
        if not self.observations:
            return np.zeros(0, dtype=float) * (u.W / u.m**2)
        return np.array([o.f_min.to_value(u.W / u.m**2) for o in self.observations]) * (
            u.W / u.m**2
        )

    def min_detectable_eirp_array(self) -> u.Quantity:
        if not self.observations:
            return np.zeros(0, dtype=float) * u.W
        return np.array([o.eirp_min().to_value(u.W) for o in self.observations]) * u.W


def beam_ledger_from_survey(
    survey: object,
    targets: object,
    *,
    epoch_utc: str = "2017-01-01T00:00:00+00:00",
    strata: Sequence[str] | None = None,
    dr4_distances_pc: np.ndarray | None = None,
) -> BeamLedger:
    """Wrap a single-beam survey and its target table losslessly as a ``BeamLedger``.

    Produces exact ``F_min`` and ``EIRP_min`` parity with :func:`min_detectable_flux`
    and :func:`min_detectable_eirp` without modifying the single-survey code path.
    """
    rs = getattr(survey, "radio_sensitivity", None)
    if rs is None:
        raise SchemaValidationError(
            f"Survey {getattr(survey, 'id', '<unknown>')!r} lacks radio_sensitivity"
        )
    rad = Radiometer(
        sefd=rs.sefd,
        snr_threshold=rs.snr_threshold,
        channel_bandwidth=rs.channel_bandwidth,
        integration_time=rs.integration_time,
        n_pol=rs.n_pol,
    )
    f_min = min_detectable_flux(rad)
    freq_ghz = getattr(survey, "frequency_ghz", None) or (1.1, 1.9)
    freq_min = float(freq_ghz[0]) * 1000.0 * u.MHz
    freq_max = float(freq_ghz[1]) * 1000.0 * u.MHz
    beam_fwhm = (
        rs.beam_fwhm_arcmin * u.arcmin
        if getattr(rs, "beam_fwhm_arcmin", None) is not None
        else GBT_LBAND_BEAM_FWHM
    )
    s_min_jy = getattr(survey, "minimum_flux_limit_jy", None)
    s_min_q = None if s_min_jy is None else float(s_min_jy) * u.Jy

    n = len(targets.names)
    if strata is not None and len(strata) != n:
        raise ValueError("strata length must match targets length")
    if dr4_distances_pc is not None and len(dr4_distances_pc) != n:
        raise ValueError("dr4_distances_pc length must match targets length")
    ra_arr = getattr(targets, "ra_deg", None)
    dec_arr = getattr(targets, "dec_deg", None)
    g3_arr = getattr(targets, "gaia_dr3_source_id", None)
    g4_arr = getattr(targets, "gaia_dr4_source_id", None)
    dist_pc = np.asarray(targets.distance.to_value(u.pc), dtype=float)
    xyz_pc = np.asarray(targets.xyz.to_value(u.pc), dtype=float)

    beams: list[BeamSpec] = []
    observations: list[TargetObservation] = []
    survey_id = str(survey.id)
    pg_id = str(survey.pointing_group_id)
    max_pc = float(getattr(survey, "domain_quarantine_max_pc", DEFAULT_DOMAIN_QUARANTINE_MAX_PC))

    for i in range(n):
        ra_i = float(ra_arr[i]) % 360.0 if ra_arr is not None else 0.0
        dec_i = float(dec_arr[i]) if dec_arr is not None else 0.0
        bid = f"{survey_id}:p{i}"
        beams.append(
            BeamSpec(
                beam_id=bid,
                pointing_id=f"{pg_id}:p{i}",
                session_id=None,
                ra_deg=ra_i,
                dec_deg=dec_i,
                beam_model="gaussian_fwhm",
                beam_fwhm=beam_fwhm,
                freq_min=freq_min,
                freq_max=freq_max,
                channel_bandwidth=rs.channel_bandwidth,
                integration_time=rs.integration_time,
                snr_threshold=rs.snr_threshold,
                n_pol=rs.n_pol,
                sefd=rs.sefd,
                minimum_flux_limit=s_min_q,
                epoch_utc=epoch_utc,
                recovery_artifact_id=getattr(survey, "fixed_power_recovery_sha256", None),
                domain_quarantine="galactic_stellar",
            )
        )
        g3 = None if g3_arr is None or g3_arr[i] is None else str(g3_arr[i])
        g4 = None if g4_arr is None or g4_arr[i] is None else str(g4_arr[i])
        dr4_d = (
            float(dr4_distances_pc[i])
            if dr4_distances_pc is not None and math.isfinite(float(dr4_distances_pc[i]))
            else None
        )
        observations.append(
            TargetObservation(
                survey_id=survey_id,
                pointing_group_id=pg_id,
                beam_id=bid,
                target_name=str(targets.names[i]),
                gaia_dr3_source_id=g3,
                gaia_dr4_source_id=g4,
                ra_deg=ra_i,
                dec_deg=dec_i,
                distance=float(dist_pc[i]) * u.pc,
                xyz=xyz_pc[i] * u.pc,
                dist_source=str(targets.dist_source[i]),
                f_min=f_min,
                theta=0.0 * u.arcmin,
                beam_fwhm=beam_fwhm,
                session_id=None,
                epoch_utc=epoch_utc,
                domain_status="galactic_stellar",
                source_class="star",
                stratum=None if strata is None else str(strata[i]),
                dr4_distance_pc=dr4_d,
                n_pol=rs.n_pol,
            )
        )
    return BeamLedger(
        survey_id=survey_id,
        pointing_group_id=pg_id,
        data_tier=str(survey.data_tier),
        beams=tuple(beams),
        observations=tuple(observations),
        source_sha256=getattr(survey, "catalog_sha256", None),
        domain_quarantine_max_pc=max_pc,
        n_quarantined_extragalactic=int(getattr(targets, "n_quarantined_extragalactic", 0)),
    )


def combine_star_efficiencies(eps_list: Sequence[float] | np.ndarray) -> float:
    """Combine per-survey / per-epoch detection efficiencies under one latent beacon per star.

    Evaluates ``1 - prod_s (1 - eps_s)`` in log1p-safe arithmetic (ruling v0.5.0-R2):
    returns ``0.0`` for an empty sequence, exact ``eps[0]`` for a single observation,
    and ``1.0`` whenever any ``eps_s == 1.0``.
    """
    arr = np.asarray(eps_list, dtype=float).reshape(-1)
    if arr.size == 0:
        return 0.0
    if not np.all(np.isfinite(arr)) or np.any((arr < 0.0) | (arr > 1.0)):
        raise ValueError("combine_star_efficiencies requires finite probabilities in [0, 1]")
    if arr.size == 1:
        return float(arr[0])
    if np.any(arr >= 1.0):
        return 1.0
    return float(np.clip(-np.expm1(np.sum(np.log1p(-arr))), 0.0, 1.0))


def combine_star_efficiency_intervals(
    lo_list: Sequence[float] | np.ndarray,
    point_list: Sequence[float] | np.ndarray,
    hi_list: Sequence[float] | np.ndarray,
) -> tuple[float, float, float]:
    """Monotonic interval composition ``[lo, point, hi]`` for one star across observations."""
    lo = np.asarray(lo_list, dtype=float).reshape(-1)
    pt = np.asarray(point_list, dtype=float).reshape(-1)
    hi = np.asarray(hi_list, dtype=float).reshape(-1)
    if not (lo.size == pt.size == hi.size):
        raise ValueError("efficiency interval arrays must have equal length")
    if lo.size and np.any((lo > pt + 1e-15) | (pt > hi + 1e-15)):
        raise ValueError("efficiency intervals require 0 <= lo <= point <= hi <= 1")
    c_lo = combine_star_efficiencies(lo)
    c_pt = combine_star_efficiencies(pt)
    c_hi = combine_star_efficiencies(hi)
    return min(c_lo, c_pt), float(np.clip(c_pt, c_lo, c_hi)), max(c_hi, c_pt)


@dataclass(frozen=True)
class MultiSurveyMergeProvenance:
    """Structured provenance summary of cross-survey / multi-epoch star deduplication."""

    survey_ids: tuple[str, ...]
    pointing_group_ids: tuple[str, ...]
    n_raw_observations_by_survey: dict[str, int]
    n_raw_observations_total: int
    n_unique_physical_stars: int
    n_cross_survey_overlaps: int
    n_multi_epoch_collapses: int
    n_shared_session_collapses: int
    n_dedup_gaia_id: int
    n_dedup_angular_fallback: int
    n_quarantined_extragalactic: int
    angular_fallback_arcsec: float

    def as_dict(self) -> dict:
        return {
            "survey_ids": list(self.survey_ids),
            "pointing_group_ids": list(self.pointing_group_ids),
            "n_raw_observations_by_survey": dict(self.n_raw_observations_by_survey),
            "n_raw_observations_total": self.n_raw_observations_total,
            "n_unique_physical_stars": self.n_unique_physical_stars,
            "n_cross_survey_overlaps": self.n_cross_survey_overlaps,
            "n_multi_epoch_collapses": self.n_multi_epoch_collapses,
            "n_shared_session_collapses": self.n_shared_session_collapses,
            "n_dedup_gaia_id": self.n_dedup_gaia_id,
            "n_dedup_angular_fallback": self.n_dedup_angular_fallback,
            "n_quarantined_extragalactic": self.n_quarantined_extragalactic,
            "angular_fallback_arcsec": self.angular_fallback_arcsec,
        }


@dataclass(frozen=True)
class DeduplicatedStar:
    """One unique physical Galactic star with all its distinct survey/epoch observations."""

    canonical_id: str
    target_name: str
    gaia_dr3_source_id: str | None
    gaia_dr4_source_id: str | None
    ra_deg: float
    dec_deg: float
    distance: u.Quantity
    xyz: u.Quantity
    dist_source: str
    observations: tuple[TargetObservation, ...]
    survey_ids: tuple[str, ...]
    n_shared_session_collapsed: int = 0


@dataclass(frozen=True)
class DeduplicatedRadioUnion:
    """Physical-star union across one or more ``BeamLedger`` instances (v0.5.0-R2, R3)."""

    stars: tuple[DeduplicatedStar, ...]
    provenance: MultiSurveyMergeProvenance

    def __len__(self) -> int:
        return len(self.stars)

    @property
    def names(self) -> np.ndarray:
        return np.asarray([s.target_name for s in self.stars], dtype=object)

    @property
    def distance(self) -> u.Quantity:
        if not self.stars:
            return np.zeros(0, dtype=float) * u.pc
        return np.array([s.distance.to_value(u.pc) for s in self.stars], dtype=float) * u.pc

    @property
    def xyz(self) -> u.Quantity:
        if not self.stars:
            return np.zeros((0, 3), dtype=float) * u.pc
        return np.vstack([s.xyz.to_value(u.pc) for s in self.stars]) * u.pc

    @property
    def dist_source(self) -> np.ndarray:
        return np.asarray([s.dist_source for s in self.stars], dtype=object)


def _gaia_conflict(a: TargetObservation, b: TargetObservation) -> bool:
    if (
        a.gaia_dr3_source_id is not None
        and b.gaia_dr3_source_id is not None
        and a.gaia_dr3_source_id != b.gaia_dr3_source_id
    ):
        return True
    return (
        a.gaia_dr4_source_id is not None
        and b.gaia_dr4_source_id is not None
        and a.gaia_dr4_source_id != b.gaia_dr4_source_id
    )


def deduplicate_multi_survey_targets(
    ledgers: Sequence[BeamLedger],
    *,
    angular_fallback_arcsec: float = 3.0,
    domain_quarantine_max_pc: float = DEFAULT_DOMAIN_QUARANTINE_MAX_PC,
) -> DeduplicatedRadioUnion:
    """Deduplicate physical stars across surveys, epochs, and shared sessions (v0.5.0-R2, R3).

    * Enforces Galactic-domain quarantine: rows tagged ``extragalactic_quarantined`` are
      excluded from the stellar union and counted; untagged rows with extragalactic
      ``source_class`` or ``distance > domain_quarantine_max_pc`` fail closed.
    * Unifies observations of the same physical star across distinct ``pointing_group_id``s
      and distinct epochs by exact ``gaia_dr3_source_id`` / ``gaia_dr4_source_id`` (with
      ``< angular_fallback_arcsec`` coordinate fallback only when a Gaia ID is absent,
      never collapsing distinct physical stars).
    * Collapses duplicate target labels that share the same ``(survey_id, beam_id)`` or
      ``(survey_id, session_id)`` (e.g. multi-planet labels on one host star in one session)
      to a single observation so one observing session is never counted twice.
    """
    if not ledgers:
        raise SchemaValidationError(
            "deduplicate_multi_survey_targets requires at least one BeamLedger"
        )
    if not (math.isfinite(angular_fallback_arcsec) and angular_fallback_arcsec > 0.0):
        raise ValueError("angular_fallback_arcsec must be finite and positive")

    raw_by_survey: dict[str, int] = {}
    galactic_obs: list[TargetObservation] = []
    n_quarantined = 0

    for led in ledgers:
        ceiling = min(float(domain_quarantine_max_pc), float(led.domain_quarantine_max_pc))
        n_quarantined += int(led.n_quarantined_extragalactic)
        raw_by_survey[led.survey_id] = raw_by_survey.get(led.survey_id, 0) + len(led.observations)
        for obs in led.observations:
            d_pc = float(obs.distance.to_value(u.pc))
            if obs.domain_status == "extragalactic_quarantined":
                n_quarantined += 1
                continue
            if d_pc > ceiling or _is_extragalactic_class(obs.source_class):
                raise SchemaValidationError(
                    f"{obs.survey_id}:{obs.target_name} (distance={d_pc:.2f} pc, "
                    f"source_class={obs.source_class!r}) violates Galactic domain quarantine "
                    f"(ceiling {ceiling:.1f} pc; v0.5.0-R3)"
                )
            galactic_obs.append(obs)

    n = len(galactic_obs)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> bool:
        ra, rb = find(a), find(b)
        if ra == rb:
            return False
        if ra < rb:
            parent[rb] = ra
        else:
            parent[ra] = rb
        return True

    n_dedup_gaia = 0
    n_dedup_angular = 0

    # Pass 1: exact canonical Gaia DR3 / DR4 string ID matches.
    seen_g3: dict[str, int] = {}
    seen_g4: dict[str, int] = {}
    for idx, obs in enumerate(galactic_obs):
        if obs.gaia_dr3_source_id is not None:
            prev = seen_g3.get(obs.gaia_dr3_source_id)
            if prev is None:
                seen_g3[obs.gaia_dr3_source_id] = idx
            elif union(prev, idx):
                n_dedup_gaia += 1
        if obs.gaia_dr4_source_id is not None:
            prev = seen_g4.get(obs.gaia_dr4_source_id)
            if prev is None:
                seen_g4[obs.gaia_dr4_source_id] = idx
            elif union(prev, idx):
                n_dedup_gaia += 1

    # Pass 2: angular fallback (< angular_fallback_arcsec) only when at least one side lacks a
    # Gaia ID and neither has conflicting Gaia IDs. Never collapses two ID-less single-epoch
    # catalog primaries (session_id=None) within the same survey.
    missing_id_indices = [
        i
        for i, o in enumerate(galactic_obs)
        if o.gaia_dr3_source_id is None and o.gaia_dr4_source_id is None
    ]
    for i in missing_id_indices:
        oi = galactic_obs[i]
        for j in range(n):
            if i == j or find(i) == find(j):
                continue
            oj = galactic_obs[j]
            if _gaia_conflict(oi, oj):
                continue
            same_survey = oi.survey_id == oj.survey_id
            if same_survey and (oi.session_id is None or oj.session_id is None):
                continue
            sep = _angular_separation_arcsec(oi.ra_deg, oi.dec_deg, oj.ra_deg, oj.dec_deg)
            if sep < angular_fallback_arcsec:
                # Verify no Gaia ID conflict across entire clusters before merging.
                ri, rj = find(i), find(j)
                ci = [galactic_obs[k] for k in range(n) if find(k) == ri]
                cj = [galactic_obs[k] for k in range(n) if find(k) == rj]
                if any(_gaia_conflict(a, b) for a in ci for b in cj):
                    continue
                if union(i, j):
                    n_dedup_angular += 1

    # Group clusters in deterministic first-seen order.
    clusters: dict[int, list[TargetObservation]] = {}
    for idx, obs in enumerate(galactic_obs):
        clusters.setdefault(find(idx), []).append(obs)

    stars: list[DeduplicatedStar] = []
    n_cross_survey_overlaps = 0
    n_multi_epoch_collapses = 0
    n_shared_session_collapses = 0

    for members in clusters.values():
        # Collapse duplicate target labels sharing the exact same (survey_id, beam_id)
        # or (survey_id, session_id) when session_id is present (multi-planet host labels).
        by_session_key: dict[tuple[str, str, str], list[TargetObservation]] = {}
        for obs in members:
            skey = (
                (obs.survey_id, "session", obs.session_id)
                if obs.session_id is not None
                else (obs.survey_id, "beam", obs.beam_id)
            )
            by_session_key.setdefault(skey, []).append(obs)

        effective_obs: list[TargetObservation] = []
        star_shared_collapsed = 0
        for group in by_session_key.values():
            # Keep the most sensitive (lowest EIRP_min / f_min) sighting, tie-breaking by order.
            best = min(group, key=lambda o: float(o.eirp_min().to_value(u.W)))
            effective_obs.append(best)
            if len(group) > 1:
                star_shared_collapsed += len(group) - 1
        n_shared_session_collapses += star_shared_collapsed

        # Count distinct-epoch observations collapsed onto the same physical star within a survey.
        by_survey_counts: dict[str, int] = {}
        for obs in effective_obs:
            by_survey_counts[obs.survey_id] = by_survey_counts.get(obs.survey_id, 0) + 1
        for cnt in by_survey_counts.values():
            if cnt > 1:
                n_multi_epoch_collapses += cnt - 1

        unique_surveys = tuple(dict.fromkeys(o.survey_id for o in effective_obs))
        if len(unique_surveys) > 1:
            n_cross_survey_overlaps += 1

        rep = members[0]
        g3 = next((o.gaia_dr3_source_id for o in members if o.gaia_dr3_source_id is not None), None)
        g4 = next((o.gaia_dr4_source_id for o in members if o.gaia_dr4_source_id is not None), None)
        canonical_id = (
            f"gaia_dr4:{g4}"
            if g4 is not None
            else (f"gaia_dr3:{g3}" if g3 is not None else f"{rep.survey_id}:{rep.target_name}")
        )
        stars.append(
            DeduplicatedStar(
                canonical_id=canonical_id,
                target_name=rep.target_name,
                gaia_dr3_source_id=g3,
                gaia_dr4_source_id=g4,
                ra_deg=rep.ra_deg,
                dec_deg=rep.dec_deg,
                distance=rep.distance,
                xyz=rep.xyz,
                dist_source=rep.dist_source,
                observations=tuple(effective_obs),
                survey_ids=unique_surveys,
                n_shared_session_collapsed=star_shared_collapsed,
            )
        )

    prov = MultiSurveyMergeProvenance(
        survey_ids=tuple(led.survey_id for led in ledgers),
        pointing_group_ids=tuple(led.pointing_group_id for led in ledgers),
        n_raw_observations_by_survey=raw_by_survey,
        n_raw_observations_total=sum(raw_by_survey.values()),
        n_unique_physical_stars=len(stars),
        n_cross_survey_overlaps=n_cross_survey_overlaps,
        n_multi_epoch_collapses=n_multi_epoch_collapses,
        n_shared_session_collapses=n_shared_session_collapses,
        n_dedup_gaia_id=n_dedup_gaia,
        n_dedup_angular_fallback=n_dedup_angular,
        n_quarantined_extragalactic=n_quarantined,
        angular_fallback_arcsec=float(angular_fallback_arcsec),
    )
    return DeduplicatedRadioUnion(stars=tuple(stars), provenance=prov)
