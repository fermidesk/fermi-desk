"""Gaia DR4 astrometric audit of the 692 Breakthrough Listen primaries (v0.3 Pilot Mission 3).

Pure kernel of ``gaia_dr4_bl692_astrometric_audit``: no file is read, no request is sent.
The registry (``fermi_desk.registry``) reads the locked catalog and the pinned pointing
overlay; the opt-in runner (``scripts/run_gaia_dr4_bl692_audit.py``) talks to the archive.
Both hand this module plain rows and get JSON-ready records back.

What it decides, per target, from frozen rules only:

1. **Identity** on a three-stage ladder. Stage A bridges a Gaia DR3 id through
   ``gaiadr4.dr3_neighbourhood`` (every edge kept; ``angular_distance`` arrives in **mas**
   and is stored in arcsec; a DR3 id is never assumed to equal a DR4 id). Stage B
   back-propagates DR4 positions from their own ``ref_epoch`` to J2000.0 and matches them
   against the overlay-corrected catalog position. Stage C matches the DR4 bright-star
   table. A target with more than one plausible counterpart is ``ambiguous_match``, never
   silently resolved.
2. **Three astrometric layers** kept side by side: DR3 main (the locked catalog), DR4 core
   (``all_source_astrometry``), DR4 consolidated (``gaia_source``), plus DR4 bright. A null
   ``ruwe`` and any ``astrometric_params`` value are preserved as they arrive.
3. **Distance**: inverse parallax of the declared basis (consolidated if the source has a
   consolidated row, else core, else bright) iff identity is established, parallax and its
   error are finite and positive, and the unrounded ratio is at least 5. Otherwise the
   pinned legacy distance is kept. ``tentative_parallax_bias`` gives a sensitivity column
   that never replaces the canonical distance.
4. **EIRP ratio and attribution**: ``(d_dr4 / d_old) ** 2`` against the locked baseline and
   one explicit ``outcome_class`` per target.

Every 64-bit Gaia id (``source_id``, ``dr3_source_id``, ``winning_source_id_astro``,
``matched_source_id``, ``source_id_secondary``, ``solution_id``) is a decimal string here
and in every record; an integer or a float in its place is a ``SchemaValidationError``.
A missing id is ``None`` in every record. Only a raw archive cell may spell a null id as the
text ``0`` (``archive_optional_id``, the Gaia@AIP serialisation); a stored ``"0"`` is refused.

The same boundary holds for the VOTable ``boolean`` flag columns (``BOOL_FLAG_COLUMNS``): a
raw cell may be spelled ``T`` / ``F`` (ESA) or ``true`` / ``false`` (Gaia@AIP), and
``archive_optional_bool_flag`` stores ``"true"`` / ``"false"`` / ``None`` for both; any other
spelling is refused, in a cell and in a stored record. A target's NSS rows are stored in one
total order (``NSS_ORDER_FIELDS``) that does not depend on the order an archive returns them.

``recompute_gaia_dr4_overlay`` rebuilds every derived number of an overlay document from
its stored per-target inputs, so a promoted artifact is re-verified offline.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import astropy.units as u

from fermi_desk.errors import ProvenanceError, SchemaValidationError, UnitValidationError

RULE_VERSION = "gaia-dr4-bl692-audit-v1"
JOB_ID = "gaia_dr4_bl692_astrometric_audit"
N_TARGETS = 692
LOCKED_CATALOG_PATH = "data/catalogs/bl_692_targets.csv"
LOCKED_CATALOG_SHA256 = "c299d61df3cd5f7eb9f2a28111fbcb1ae0c375a1dc7f219b2e86fdb005716ee2"
POINTING_OVERLAY_PATH = "data/adversary_claims/isaacson_2017_dec_sign_flip.yaml"
POINTING_OVERLAY_SHA256 = "7d976fe57e93ca1f38020529ae7e7f2fe106074576223c914547568b35027e74"
N_POINTING_CORRECTIONS = 14
RELEASE = "gaiadr4"

# ------------------------------------------------------------------ frozen rules
TARGET_EPOCH = 2000.0 * u.yr  # J2000.0: the epoch of the locked catalog positions
DR4_REFERENCE_EPOCH = 2017.5 * u.yr  # nominal; each row's own ref_epoch is what is used
MATCH_RADIUS = 3.0 * u.arcsec  # primary match, after back-propagation to J2000.0
CONE_RADIUS = 60.0 * u.arcsec  # pre-propagation search cone (3.4 arcsec/yr over 17.5 yr)
ESCALATED_CONE_RADIUS = 180.0 * u.arcsec  # for targets unmatched in the first cone
CANDIDATE_RECORD_RADIUS = 10.0 * u.arcsec  # candidates kept in the record for audit
MAGNITUDE_TOLERANCE = 4.0 * u.mag  # |G - V| of a plausible primary
BRIGHT_VMAG = 4.5  # a bright-table positional match needs a catalog V at or below this
MIN_PARALLAX_SNR = 5.0  # unrounded parallax / parallax_error
MAJOR_EIRP_RATIO = 2.0  # >= 2 or <= 1/2
HIP1692_CLASS_EIRP_RATIO = 10.0  # >= 10 or <= 1/10
RECOMPUTE_TOLERANCE = 1e-9
# Known-identity position control and the evidence a decision needs (frozen in the spec).
MIN_POSITION_CONTROLS = 400  # Stage A matches with a DR4 position
MIN_POSITION_CONTROL_RECOVERY = 0.9  # fraction of them within MATCH_RADIUS at J2000.0
MIN_ESTABLISHED_IDENTITIES = 554  # 80% of the 692 targets
MIN_EVALUABLE_DR3_BASELINE = 414  # 80% of the 517 targets with a DR3 parallax distance
DECISIONS = ("qualified_null", "qualified_failed_screen", "inconclusive", "underpowered")

BASIS_PRIORITY = ("consolidated", "core", "bright")
BASIS_TABLE = {
    "consolidated": "gaiadr4.gaia_source",
    "core": "gaiadr4.all_source_astrometry",
    "bright": "gaiadr4.bright_source_astrometry",
}
DR4_DISTANCE_SOURCE = "gaia_dr4_inverse_parallax"
LEGACY_FALLBACK = "legacy_fallback"
BASELINE_DR3_PARALLAX = "gaia_dr3_parallax"
BASELINE_LEGACY = "isaacson_2017_vizier"

OUTCOME_CLASSES = (
    "unchanged",
    "measurement_shift",
    "model_change_nss",
    "origin_change_consolidated_vs_core",
    "first_gaia_parallax",
    "no_usable_parallax",
    "ambiguous_match",
    "unmatched",
)
IDENTITY_STATUSES = ("matched", "ambiguous_match", "unmatched")
STAGE_A_STATUSES = ("matched", "ambiguous_match", "no_probable_match", "disappeared")
STAGE_A_TOPOLOGIES = ("one_to_one", "split", "merge", "split_and_merge", "disappeared")
STAGE_B_STATUSES = ("matched", "ambiguous_match", "unmatched")
STAGE_C_STATUSES = ("matched_by_id", "matched_by_position", "ambiguous", "none")

NSS_TABLES = (
    "gaiadr4.nss_acceleration_astro",
    "gaiadr4.nss_two_body_orbit",
    "gaiadr4.nss_multiple_orbits",
    "gaiadr4.nss_vim_fl",
    "gaiadr4.nss_resolved_pair",
    "gaiadr4.nss_multiplicity",
)
PINNED_TABLES = (
    "gaiadr4.dr3_neighbourhood",
    "gaiadr4.gaia_source",
    "gaiadr4.all_source_astrometry",
    "gaiadr4.all_source_flags",
    "gaiadr4.bright_source_astrometry",
    *NSS_TABLES,
)

# ------------------------------------------------------- pinned archive columns
# The columns of the production gaiadr4 schema this audit reads (ESA VOSI, 2026-12-02).
# Two traps are pinned here on purpose: the consolidated and core tables name the solved
# parameter set ``astrometric_params`` (DR3 called it ``astrometric_params_solved``), and
# every NSS table discriminates on ``solution_type`` (not ``nss_solution_type``).
TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "gaiadr4.dr3_neighbourhood": (
        "dr3_source_id",
        "source_id",
        "angular_distance",
        "magnitude_difference",
        "proper_motion_propagation",
        "probable_match",
    ),
    "gaiadr4.all_source_astrometry": (
        "solution_id",
        "source_id",
        "designation",
        "quality_flag",
        "spurious_class",
        "unreliable_astrometry",
        "in_gaia_source",
        "astro_pipeline",
        "ref_epoch",
        "ra",
        "ra_error",
        "dec",
        "dec_error",
        "parallax",
        "parallax_error",
        "parallax_over_error",
        "pmra",
        "pmra_error",
        "pmdec",
        "pmdec_error",
        "pm",
        "astrometric_params",
        "tentative_parallax_bias",
        "blended",
        "astrometric_gof_al",
        "astrometric_excess_noise",
        "ruwe",
        "duplicated_source",
        "astrometric_duplicate_source_id",
        "raw_g_mean_mag",
    ),
    "gaiadr4.gaia_source": (
        "solution_id",
        "designation",
        "source_id",
        "winning_source_id_astro",
        "astrometry_origin",
        "unreliable_astrometry",
        "ref_epoch",
        "ra",
        "ra_error",
        "dec",
        "dec_error",
        "parallax",
        "parallax_error",
        "parallax_over_error",
        "pm",
        "pmra",
        "pmra_error",
        "pmdec",
        "pmdec_error",
        "astrometric_params",
        "tentative_parallax_bias",
        "blended",
        "astrometric_gof_al",
        "astrometric_excess_noise",
        "ruwe",
        "phot_g_mean_mag",
        "bp_rp",
    ),
    "gaiadr4.all_source_flags": (
        "source_id",
        "in_gaia_source",
        "non_single_star",
        "sea_env_flag",
        "has_epoch_astrometry",
    ),
    "gaiadr4.bright_source_astrometry": (
        "solution_id",
        "source_id",
        "designation",
        "ref_epoch",
        "matched_source_id",
        "ra",
        "ra_error",
        "dec",
        "dec_error",
        "parallax",
        "parallax_error",
        "parallax_over_error",
        "pmra",
        "pmra_error",
        "pmdec",
        "pmdec_error",
        "pm",
        "astrometric_params",
        "ruwe",
    ),
    "gaiadr4.nss_acceleration_astro": (
        "solution_id",
        "source_id",
        "solution_type",
        "parallax",
        "parallax_error",
        "ruwe",
        "tuwe",
        "significance",
        "gof",
        "flags",
    ),
    "gaiadr4.nss_two_body_orbit": (
        "solution_id",
        "source_id",
        "solution_type",
        "original_solution_types",
        "subtype",
        "parallax",
        "parallax_error",
        "period",
        "eccentricity",
        "semi_major_axis",
        "significance",
        "gof",
        "tuwe",
        "flags",
    ),
    "gaiadr4.nss_multiple_orbits": (
        "solution_id",
        "source_id",
        "solution_type",
        "subtype",
        "parallax",
        "parallax_error",
        "period",
        "period2",
        "significance",
        "gof",
        "tuwe",
        "flags",
    ),
    "gaiadr4.nss_vim_fl": (
        "solution_id",
        "source_id",
        "solution_type",
        "parallax",
        "parallax_error",
        "significance",
        "gof",
        "tuwe",
        "flags",
    ),
    "gaiadr4.nss_resolved_pair": (
        "solution_id",
        "source_id",
        "source_id_secondary",
        "solution_type",
        "parallax",
        "parallax_error",
        "separation",
        "separation_au",
        "tuwe_primary",
        "tuwe_secondary",
        "flags",
    ),
    "gaiadr4.nss_multiplicity": (
        "solution_id",
        "source_id",
        "number_of_pairs",
        "related_sources",
    ),
}
# Hipparcos-2 cross-match tables of earlier releases that gaiadr4 does not publish. The
# audit never queries them; the runner records their absence as it was verified.
ABSENT_HIPPARCOS2_TABLES = (
    "gaiadr4.hipparcos2_best_neighbour",
    "gaiadr4.hipparcos2_neighbourhood",
)
# The layer join: one row per core source, its consolidated and flag rows beside it.
JOIN_PREFIXES: dict[str, str] = {"core": "c_", "consolidated": "g_", "flags": "f_"}
LAYER_TABLE = {
    "core": "gaiadr4.all_source_astrometry",
    "consolidated": "gaiadr4.gaia_source",
    "flags": "gaiadr4.all_source_flags",
    "bright": "gaiadr4.bright_source_astrometry",
}
LAYER_JOIN_COLUMNS: tuple[str, ...] = tuple(
    f"{prefix}{column}"
    for layer, prefix in JOIN_PREFIXES.items()
    for column in TABLE_COLUMNS[LAYER_TABLE[layer]]
)
PRIMARY_SERVICE_ID = "esa_gaia_tap"
MIRROR_SERVICE_ID = "aip_gaia_tap"
OUTPUT_PATH = "data/catalogs/bl_692_gaia_dr4_overlay.json"
SCHEMA_PROBE_COLUMNS = ("schema_name", "table_name", "column_name")
QUERY_BRIDGE_FORWARD = "bridge_forward"
QUERY_BRIDGE_REVERSE = "bridge_reverse"
QUERY_LAYERS_BY_ID = "layers_by_id"
QUERY_LAYERS_BY_CONE = "layers_by_cone"
QUERY_BRIGHT = "bright_all"
NSS_QUERY_IDS: dict[str, str] = {table: table.split(".", 1)[1] for table in NSS_TABLES}
# query_id -> the columns its reply must carry, in order.
QUERY_COLUMNS: dict[str, tuple[str, ...]] = {
    QUERY_BRIDGE_FORWARD: TABLE_COLUMNS["gaiadr4.dr3_neighbourhood"],
    QUERY_BRIDGE_REVERSE: TABLE_COLUMNS["gaiadr4.dr3_neighbourhood"],
    QUERY_LAYERS_BY_ID: LAYER_JOIN_COLUMNS,
    QUERY_LAYERS_BY_CONE: LAYER_JOIN_COLUMNS,
    QUERY_BRIGHT: TABLE_COLUMNS["gaiadr4.bright_source_astrometry"],
    **{NSS_QUERY_IDS[table]: TABLE_COLUMNS[table] for table in NSS_TABLES},
}

# The flag columns both mirrors declare as VOTable ``datatype="boolean"`` (read from the FIELD
# elements of the live replies of 2026-12-03 and 2026-12-09). ESA writes such a cell as
# ``T`` / ``F``, Gaia@AIP as ``true`` / ``false``; a record stores ``"true"`` / ``"false"``.
# ``blended``, ``quality_flag``, ``spurious_class``, ``astro_pipeline``, ``sea_env_flag`` and
# ``non_single_star`` are integer codes on both mirrors and are not in this list.
BOOL_FLAG_COLUMNS: tuple[str, ...] = (
    "unreliable_astrometry",
    "in_gaia_source",
    "duplicated_source",
    "has_epoch_astrometry",
)

# archive column -> (record key, kind). Physical columns are parsed and carry their unit
# in the key; ids stay decimal strings; a boolean flag is stored in its canonical spelling;
# every other flag-like column stays the archive's own text (its VOTable datatype is not
# assumed).
_F, _N, _T, _ID, _B = "float", "int", "text", "id", "bool_flag"
_ASTROMETRY_FIELDS: dict[str, tuple[str, str]] = {
    **{column: (column, _B) for column in BOOL_FLAG_COLUMNS},
    "source_id": ("source_id", _ID),
    "solution_id": ("solution_id", _ID),
    "designation": ("designation", _T),
    "ref_epoch": ("ref_epoch_yr", _F),
    "ra": ("ra_deg", _F),
    "ra_error": ("ra_error_mas", _F),
    "dec": ("dec_deg", _F),
    "dec_error": ("dec_error_mas", _F),
    "parallax": ("parallax_mas", _F),
    "parallax_error": ("parallax_error_mas", _F),
    "parallax_over_error": ("parallax_over_error", _F),
    "pm": ("pm_mas_yr", _F),
    "pmra": ("pmra_mas_yr", _F),
    "pmra_error": ("pmra_error_mas_yr", _F),
    "pmdec": ("pmdec_mas_yr", _F),
    "pmdec_error": ("pmdec_error_mas_yr", _F),
    "astrometric_params": ("astrometric_params", _N),
    "tentative_parallax_bias": ("tentative_parallax_bias_mas", _F),
    "astrometric_gof_al": ("astrometric_gof_al", _F),
    "astrometric_excess_noise": ("astrometric_excess_noise_mas", _F),
    "ruwe": ("ruwe", _F),
    "raw_g_mean_mag": ("raw_g_mean_mag", _F),
    "phot_g_mean_mag": ("phot_g_mean_mag", _F),
    "bp_rp": ("bp_rp", _F),
    "winning_source_id_astro": ("winning_source_id_astro", _ID),
    "astrometric_duplicate_source_id": ("astrometric_duplicate_source_id", _ID),
    "matched_source_id": ("matched_source_id", _ID),
}
MAX_FLAG_TEXT = 64  # a flag-like cell longer than this is not a flag

# ------------------------------------------------------------- sentinel targets
# The targets an audit reports by name are input data (``fixed_catalog.sentinels`` of the
# frozen mission spec), never a table in this module: no target name appears in the kernel
# and no rule below treats a sentinel differently from any other target. A sentinel has
# one of three roles:
#
# - the distance reference: a target whose Gaia DR3 distance the audit confirms or revises;
# - a primary with only a two-parameter Gaia DR3 solution. The locked catalog carries no
#   id for it (SPEC.md ruling v0.2.1-R5, scope limit b), so the spec supplies its DR3 id,
#   which is then bridged like any other DR3 id;
# - a catalog row that carries a DR3 id but still uses the legacy distance (no usable DR3
#   parallax).
ROLE_DISTANCE_REFERENCE = "dr3_distance_reference"
ROLE_TWO_PARAMETER = "two_parameter_dr3"
ROLE_LEGACY_FALLBACK = "dr3_id_legacy_fallback"
SENTINEL_ROLE_ORDER: tuple[str, ...] = (
    ROLE_DISTANCE_REFERENCE,
    ROLE_TWO_PARAMETER,
    ROLE_LEGACY_FALLBACK,
)


@dataclass(frozen=True)
class Sentinel:
    """One target the audit reports by name: pre-registered input, not a rule.

    ``dr3_source_id`` is the Gaia DR3 id the mission spec asserts for the target, as a
    decimal string: the id the distance reference must still carry in the catalog, or the
    id supplied for a two-parameter primary whose catalog row has none. It is ``None`` for
    a legacy-fallback row, whose own catalog id is used.
    """

    target_name: str
    role: str
    dr3_source_id: str | None


_ID_RE = re.compile(r"[1-9][0-9]{0,18}")
_FLOAT_NULLS = frozenset({"", "nan", "null", "none"})
_BOOL_CELLS = {
    "true": True,
    "t": True,
    "1": True,
    "false": False,
    "f": False,
    "0": False,
}


# ============================================================ ids and archive cells
def require_id(value: object, what: str) -> str:
    """A 64-bit Gaia identifier as an exact decimal string; anything else is refused.

    An ``int`` or ``float`` is rejected even when its value would print correctly: an id
    that has passed through IEEE-754 once cannot be trusted afterwards.
    """
    if type(value) is not str or _ID_RE.fullmatch(value) is None or int(value) >= 2**63:
        raise SchemaValidationError(
            f"{what} must be a decimal string of a positive 64-bit id, got "
            f"{type(value).__name__} {value!r}"
        )
    return value


def optional_id(value: object, what: str) -> str | None:
    """``require_id`` for a nullable id column (an empty cell is ``None``).

    Strictly positive-only: this is what every assembled or stored record is checked with,
    so a stored missing id is JSON ``null`` and a stored ``"0"`` is refused. A raw archive
    cell goes through ``archive_optional_id`` instead.
    """
    if value is None or (type(value) is str and not value.strip()):
        return None
    return require_id(value.strip() if type(value) is str else value, what)


# How a TAP service may write SQL NULL in a 64-bit integer id cell when its VOTable declares
# no ``<VALUES null="..."/>``: Gaia@AIP (Daiquiri) writes the text ``0`` where ESA writes an
# empty cell (observed 2026-12-03 on ``bright_source_astrometry.matched_source_id``). Zero
# is never a Gaia ``source_id`` or ``solution_id``, so the sentinel cannot hide a real id.
ARCHIVE_NULL_ID_CELL = "0"


def is_archive_null_id(value: object) -> bool:
    """Whether a raw archive cell is exactly the zero text sentinel of a null id."""
    return type(value) is str and value == ARCHIVE_NULL_ID_CELL


def archive_optional_id(value: object, what: str) -> str | None:
    """``optional_id`` for one raw TAP VOTable cell of a nullable id column.

    The only place the zero sentinel is read as null: an empty cell (ESA) and the exact
    text ``0`` (Gaia@AIP) both become ``None``, so the two mirrors give identical records.
    The cell must still be text: an ``int`` or ``float`` zero, ``"00"``, ``"-0"`` and any
    other spelling are refused exactly as ``optional_id`` refuses them. Never use this on
    an assembled or stored record.
    """
    if is_archive_null_id(value):
        return None
    return optional_id(value, what)


# How a record stores a VOTable ``boolean`` flag, and the raw spellings read as each value:
# ESA writes ``T`` / ``F`` and Gaia@AIP ``true`` / ``false`` for the same cell (observed
# 2026-12-09 on all six boolean flag fields of the three layers). Nothing else is a boolean
# here: another case, ``1`` / ``0`` or ``?`` is refused, never guessed.
BOOL_FLAG_TRUE, BOOL_FLAG_FALSE = "true", "false"
ARCHIVE_BOOL_FLAG_CELLS: dict[str, str] = {
    "T": BOOL_FLAG_TRUE,
    "true": BOOL_FLAG_TRUE,
    "F": BOOL_FLAG_FALSE,
    "false": BOOL_FLAG_FALSE,
}


def optional_bool_flag(value: object, what: str) -> str | None:
    """A boolean flag as a record stores it: exactly ``"true"``, ``"false"`` or ``None``.

    This is what every assembled or stored record is checked with, so a stored ``"T"``, a
    stored ``True`` and any other spelling are refused. A raw archive cell goes through
    ``archive_optional_bool_flag`` instead.
    """
    if value is None:
        return None
    if type(value) is not str or value not in (BOOL_FLAG_TRUE, BOOL_FLAG_FALSE):
        raise SchemaValidationError(
            f"{what} must be {BOOL_FLAG_TRUE!r}, {BOOL_FLAG_FALSE!r} or null, got "
            f"{type(value).__name__} {value!r}"
        )
    return value


def archive_optional_bool_flag(value: object, what: str) -> str | None:
    """``optional_bool_flag`` for one raw TAP VOTable cell of a ``boolean`` flag column.

    The only place a mirror's spelling is read: ``T`` and ``true`` become ``"true"``, ``F``
    and ``false`` become ``"false"``, an empty cell is ``None``, so the two mirrors give
    identical records. The cell must be text and must be exactly one of those spellings:
    a ``bool``, a number, another case or padding inside the value is refused. Never use
    this on an assembled or stored record.
    """
    if value is None or (type(value) is str and not value.strip()):
        return None
    if type(value) is not str or value not in ARCHIVE_BOOL_FLAG_CELLS:
        raise SchemaValidationError(
            f"{what} is {type(value).__name__} {value!r}, not a VOTable boolean spelled "
            f"{sorted(ARCHIVE_BOOL_FLAG_CELLS)}"
        )
    return ARCHIVE_BOOL_FLAG_CELLS[value]


def cell_float(value: object, what: str) -> float | None:
    """One numeric archive cell: ``None`` for an empty / NaN cell, a finite float otherwise."""
    if value is None:
        return None
    if type(value) is not str:
        raise SchemaValidationError(f"{what}: archive cells are text, got {type(value).__name__}")
    text = value.strip()
    if text.lower() in _FLOAT_NULLS:
        return None
    try:
        number = float(text)
    except ValueError:
        raise SchemaValidationError(f"{what} is {value!r}, not a number") from None
    return number if math.isfinite(number) else None


def cell_int(value: object, what: str) -> int | None:
    """One small-integer archive cell (flags, bit masks, counts); never used for an id."""
    if value is None:
        return None
    if type(value) is not str:
        raise SchemaValidationError(f"{what}: archive cells are text, got {type(value).__name__}")
    text = value.strip()
    if text.lower() in _FLOAT_NULLS:
        return None
    if re.fullmatch(r"-?[0-9]{1,9}", text) is None:
        raise SchemaValidationError(f"{what} is {value!r}, not a small integer")
    return int(text)


def cell_bool(value: object, what: str) -> bool | None:
    """One boolean archive cell in any VOTable spelling; ``None`` for an empty cell."""
    if value is None:
        return None
    if type(value) is not str:
        raise SchemaValidationError(f"{what}: archive cells are text, got {type(value).__name__}")
    text = value.strip().lower()
    if not text:
        return None
    if text not in _BOOL_CELLS:
        raise SchemaValidationError(f"{what} is {value!r}, not a boolean")
    return _BOOL_CELLS[text]


def cell_text(value: object) -> str | None:
    """One text archive cell, stripped; ``None`` when empty."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def canonical_sha256(obj: object) -> str:
    """SHA-256 of the canonical JSON of ``obj`` (sorted keys, compact, NaN refused)."""
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def seal_overlay(doc: Mapping[str, Any]) -> dict[str, Any]:
    """``doc`` with ``content_sha256`` (re)computed over everything else."""
    body = {key: value for key, value in doc.items() if key != "content_sha256"}
    return {**body, "content_sha256": canonical_sha256(body)}


def overlay_bytes(doc: Mapping[str, Any]) -> bytes:
    """Canonical on-disk serialisation (the 5 MB budget is for these bytes)."""
    return (json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode(
        "utf-8"
    )


# ================================================================ unit-checked physics
def _quantity(value: object, unit: u.UnitBase, name: str) -> u.Quantity:
    if not isinstance(value, u.Quantity) or not value.unit.is_equivalent(unit):
        raise UnitValidationError(f"{name} must be an astropy Quantity convertible to {unit}")
    return value


def angular_separation(
    ra1: u.Quantity, dec1: u.Quantity, ra2: u.Quantity, dec2: u.Quantity
) -> u.Quantity:
    """Great-circle separation (Vincenty form: exact at every separation)."""
    a1, d1, a2, d2 = (
        _quantity(q, u.rad, name).to_value(u.rad)
        for q, name in ((ra1, "ra1"), (dec1, "dec1"), (ra2, "ra2"), (dec2, "dec2"))
    )
    da = a2 - a1
    num = math.hypot(
        math.cos(d2) * math.sin(da),
        math.cos(d1) * math.sin(d2) - math.sin(d1) * math.cos(d2) * math.cos(da),
    )
    den = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(da)
    return (math.atan2(num, den) * u.rad).to(u.arcsec)


def back_propagate(
    ra: u.Quantity,
    dec: u.Quantity,
    pmra: u.Quantity | None,
    pmdec: u.Quantity | None,
    ref_epoch: u.Quantity,
    target_epoch: u.Quantity = TARGET_EPOCH,
) -> tuple[u.Quantity, u.Quantity, bool]:
    """ICRS position moved from ``ref_epoch`` to ``target_epoch`` by proper motion alone.

    ``pmra`` is ``mu_alpha* = mu_alpha cos(delta)``, as Gaia publishes it. The unit vector
    is displaced along the local tangent plane, ``r' = r + dt (pmra p + pmdec q)``, and
    re-normalised: to first order this is ``d_alpha = pmra dt / cos(delta)``,
    ``d_delta = pmdec dt``, and it stays regular at the poles. Radial velocity and parallax
    terms are omitted (below 0.1 arcsec over 17.5 yr for every star of the sample).

    Returns ``(ra, dec, pm_propagated)``. Without a finite proper motion the position is
    returned unchanged and ``pm_propagated`` is ``False``.
    """
    a = _quantity(ra, u.rad, "ra").to_value(u.rad)
    d = _quantity(dec, u.rad, "dec").to_value(u.rad)
    t0 = _quantity(ref_epoch, u.yr, "ref_epoch").to_value(u.yr)
    t1 = _quantity(target_epoch, u.yr, "target_epoch").to_value(u.yr)
    if pmra is None or pmdec is None:
        return (a * u.rad).to(u.deg), (d * u.rad).to(u.deg), False
    rate = u.rad / u.yr
    mu_a = _quantity(pmra, rate, "pmra").to_value(rate)
    mu_d = _quantity(pmdec, rate, "pmdec").to_value(rate)
    if not (math.isfinite(mu_a) and math.isfinite(mu_d) and math.isfinite(t0)):
        return (a * u.rad).to(u.deg), (d * u.rad).to(u.deg), False
    dt = t1 - t0
    sa, ca, sd, cd = math.sin(a), math.cos(a), math.sin(d), math.cos(d)
    east = (-sa, ca, 0.0)
    north = (-sd * ca, -sd * sa, cd)
    vec = [
        r + dt * (mu_a * p + mu_d * q)
        for r, p, q in zip((cd * ca, cd * sa, sd), east, north, strict=True)
    ]
    ra_new = math.atan2(vec[1], vec[0]) % (2.0 * math.pi)
    dec_new = math.atan2(vec[2], math.hypot(vec[0], vec[1]))
    return (ra_new * u.rad).to(u.deg), (dec_new * u.rad).to(u.deg), True


def inverse_parallax_distance(parallax: u.Quantity) -> u.Quantity:
    """``d [pc] = 1000 / parallax [mas]`` for a strictly positive, finite parallax."""
    value = _quantity(parallax, u.mas, "parallax").to_value(u.mas)
    if not (math.isfinite(value) and value > 0.0):
        raise UnitValidationError("an inverse-parallax distance needs a finite parallax > 0")
    return (1000.0 / value) * u.pc


def parallax_snr(parallax: u.Quantity, parallax_error: u.Quantity) -> float:
    """The unrounded ``parallax / parallax_error`` (never the archive's rounded column)."""
    value = _quantity(parallax, u.mas, "parallax").to_value(u.mas)
    error = _quantity(parallax_error, u.mas, "parallax_error").to_value(u.mas)
    return float(value / error)


def eirp_ratio(distance_new: u.Quantity, distance_old: u.Quantity) -> float:
    """``(d_new / d_old) ** 2``: how the minimum detectable EIRP of one pointing scales."""
    new = _quantity(distance_new, u.pc, "distance_new").to_value(u.pc)
    old = _quantity(distance_old, u.pc, "distance_old").to_value(u.pc)
    if not (new > 0.0 and old > 0.0):
        raise UnitValidationError("an EIRP ratio needs two positive distances")
    return float((new / old) ** 2)


def is_major_eirp_shift(ratio: float) -> bool:
    return bool(ratio >= MAJOR_EIRP_RATIO or ratio <= 1.0 / MAJOR_EIRP_RATIO)


def is_hip1692_class_jump(ratio: float) -> bool:
    return bool(ratio >= HIP1692_CLASS_EIRP_RATIO or ratio <= 1.0 / HIP1692_CLASS_EIRP_RATIO)


# ===================================================================== targets
@dataclass(frozen=True)
class AuditTarget:
    """One primary of the locked catalog, with the pinned pointing overlay applied in memory.

    ``catalog_*`` are the verbatim published coordinates; ``ra_j2000_deg`` /
    ``dec_j2000_deg`` are what every match uses (identical except for the corrected
    pointings). ``bridge_dr3_source_id`` is the DR3 id Stage A starts from: the catalog's
    own, or the known id of a two-parameter DR3 primary.
    """

    target_index: int
    target_name: str
    catalog_ra_deg: float
    catalog_dec_deg: float
    ra_j2000_deg: float
    dec_j2000_deg: float
    pointing_corrected: bool
    vmag: float | None
    dist_pc: float
    dist_source: str
    dist_legacy_pc: float | None
    gaia_dr3_source_id: str | None
    gaia_parallax_mas: float | None
    gaia_parallax_err_mas: float | None
    gaia_ruwe: float | None
    bridge_dr3_source_id: str | None
    bridge_id_origin: str | None
    sentinel_role: str | None

    def target_block(self) -> dict[str, Any]:
        return {
            "target_index": self.target_index,
            "target_name": self.target_name,
            "catalog_ra_deg": self.catalog_ra_deg,
            "catalog_dec_deg": self.catalog_dec_deg,
            "ra_j2000_deg": self.ra_j2000_deg,
            "dec_j2000_deg": self.dec_j2000_deg,
            "pointing_corrected": self.pointing_corrected,
            "vmag": self.vmag,
            "sentinel_role": self.sentinel_role,
        }

    def baseline_block(self) -> dict[str, Any]:
        """The DR3 main layer, exactly as the locked catalog holds it."""
        return {
            "gaia_dr3_source_id": self.gaia_dr3_source_id,
            "gaia_parallax_mas": self.gaia_parallax_mas,
            "gaia_parallax_err_mas": self.gaia_parallax_err_mas,
            "gaia_ruwe": self.gaia_ruwe,
            "dist_pc": self.dist_pc,
            "dist_source": self.dist_source,
            "dist_legacy_pc": self.dist_legacy_pc,
        }


def prepare_targets(
    catalog_rows: Sequence[Mapping[str, object]],
    corrected_positions: Mapping[str, tuple[float, float]],
    sentinels: Sequence[Sentinel] = (),
    *,
    expected_n: int | None = N_TARGETS,
) -> tuple[AuditTarget, ...]:
    """Audit targets from the locked catalog rows and the overlay's corrected positions.

    ``catalog_rows`` are the catalog's rows with every cell as text (``None`` when empty),
    in file order; ``corrected_positions`` maps a corrected target to its J2000 truth;
    ``sentinels`` are the targets the frozen mission spec reports by name. Nothing is
    written anywhere: the catalog is input only.

    Raises ``ProvenanceError`` when the rows are not the audited catalog (count, distinct
    names, an overlay entry for an unknown target, a sentinel that is not in the state its
    role describes).
    """
    names = [cell_text(row.get("target_name")) for row in catalog_rows]
    if any(name is None for name in names) or len(set(names)) != len(names):
        raise ProvenanceError("the catalog must hold one row per distinct target_name")
    if expected_n is not None and len(names) != expected_n:
        raise ProvenanceError(f"expected {expected_n} targets, the catalog holds {len(names)}")
    unknown = sorted(set(corrected_positions) - set(names))
    if unknown:
        raise ProvenanceError(f"the pointing overlay corrects unknown targets {unknown}")
    if len({s.target_name for s in sentinels}) != len(sentinels):
        raise ProvenanceError("a sentinel target is listed twice")
    roles = {s.target_name: s.role for s in sentinels}
    supplied_ids = {
        s.target_name: s.dr3_source_id for s in sentinels if s.role == ROLE_TWO_PARAMETER
    }
    targets = []
    for index, row in enumerate(catalog_rows):
        name = str(names[index])
        what = f"catalog row {name}"
        ra = cell_float(row.get("ra_deg"), f"{what} ra_deg")
        dec = cell_float(row.get("dec_deg"), f"{what} dec_deg")
        dist = cell_float(row.get("dist_pc"), f"{what} dist_pc")
        dist_source = cell_text(row.get("dist_source"))
        if ra is None or dec is None or dist is None or dist <= 0.0 or dist_source is None:
            raise ProvenanceError(f"{what}: position, dist_pc and dist_source are required")
        catalog_id = optional_id(row.get("gaia_dr3_source_id"), f"{what} gaia_dr3_source_id")
        known = supplied_ids.get(name)
        if catalog_id is not None:
            bridge, origin = catalog_id, "catalog"
        elif known is not None:
            bridge, origin = require_id(known, f"{name} known DR3 id"), "known_two_parameter_dr3"
        else:
            bridge, origin = None, None
        corrected = corrected_positions.get(name)
        targets.append(
            AuditTarget(
                target_index=index,
                target_name=name,
                catalog_ra_deg=ra,
                catalog_dec_deg=dec,
                ra_j2000_deg=float(corrected[0]) if corrected else ra,
                dec_j2000_deg=float(corrected[1]) if corrected else dec,
                pointing_corrected=corrected is not None,
                vmag=cell_float(row.get("vmag"), f"{what} vmag"),
                dist_pc=dist,
                dist_source=dist_source,
                dist_legacy_pc=cell_float(row.get("dist_legacy_pc"), f"{what} dist_legacy_pc"),
                gaia_dr3_source_id=catalog_id,
                gaia_parallax_mas=cell_float(row.get("gaia_parallax_mas"), f"{what} parallax"),
                gaia_parallax_err_mas=cell_float(
                    row.get("gaia_parallax_err_mas"), f"{what} parallax error"
                ),
                gaia_ruwe=cell_float(row.get("gaia_ruwe"), f"{what} ruwe"),
                bridge_dr3_source_id=bridge,
                bridge_id_origin=origin,
                sentinel_role=roles.get(name),
            )
        )
    bridge_ids = [t.bridge_dr3_source_id for t in targets if t.bridge_dr3_source_id is not None]
    if len(set(bridge_ids)) != len(bridge_ids):
        raise ProvenanceError("two targets would bridge the same Gaia DR3 id")
    _check_sentinels({t.target_name: t for t in targets}, sentinels)
    return tuple(targets)


def _check_sentinels(by_name: Mapping[str, AuditTarget], sentinels: Sequence[Sentinel]) -> None:
    """Every sentinel is in the catalog, in the state its role describes."""
    missing = sorted({s.target_name for s in sentinels} - set(by_name))
    if missing:
        raise ProvenanceError(f"sentinel targets {missing} are not in the catalog")
    for sentinel in sentinels:
        name, target = sentinel.target_name, by_name[sentinel.target_name]
        legacy = target.dist_source == BASELINE_LEGACY
        if sentinel.role == ROLE_DISTANCE_REFERENCE:
            asserted = require_id(sentinel.dr3_source_id, f"sentinel {name} dr3_source_id")
            if target.gaia_dr3_source_id != asserted:
                raise ProvenanceError(f"{name} no longer carries Gaia DR3 id {asserted}")
        elif sentinel.role == ROLE_TWO_PARAMETER:
            require_id(sentinel.dr3_source_id, f"sentinel {name} dr3_source_id")
            if target.gaia_dr3_source_id is not None or not legacy:
                raise ProvenanceError(f"{name} is no longer an id-less legacy-distance primary")
        elif sentinel.role == ROLE_LEGACY_FALLBACK:
            if sentinel.dr3_source_id is not None:
                raise ProvenanceError(f"{name}: a legacy-fallback sentinel uses the catalog's id")
            if target.gaia_dr3_source_id is None or not legacy:
                raise ProvenanceError(f"{name} is no longer a DR3-id legacy-distance primary")
        else:
            raise ProvenanceError(f"{name}: unknown sentinel role {sentinel.role!r}")


# ====================================================== archive rows -> record blocks
def _convert(column: str, value: object, what: str) -> tuple[str, Any]:
    """One raw archive cell as ``(record key, value)`` under the pinned field table.

    An id cell is decoded with ``archive_optional_id`` (the zero sentinel of a null id is
    ``None``); a layer's own ``source_id`` is then required by ``layer_from_cells``. A
    boolean flag cell is decoded with ``archive_optional_bool_flag`` (one stored spelling
    for every mirror).
    """
    key, kind = _ASTROMETRY_FIELDS.get(column, (column, _T))
    if kind == _ID:
        return key, archive_optional_id(value, what)
    if kind == _B:
        return key, archive_optional_bool_flag(value, what)
    if kind == _F:
        return key, cell_float(value, what)
    if kind == _N:
        return key, cell_int(value, what)
    text = cell_text(value)
    if text is not None and len(text) > MAX_FLAG_TEXT:
        raise SchemaValidationError(f"{what}: a {len(text)}-character cell is not a flag")
    return key, text


def layer_from_cells(
    layer: str, cells: Mapping[str, object], *, prefix: str = ""
) -> dict[str, Any] | None:
    """One DR4 layer (``core`` / ``consolidated`` / ``flags`` / ``bright``) from text cells.

    ``cells`` maps ``prefix + column`` to the archive's text cell (``None`` when empty).
    Returns ``None`` when the layer's ``source_id`` cell is empty: the source has no row in
    that table (a LEFT JOIN miss). Nothing is filtered: a null ``ruwe`` stays ``None`` and
    ``astrometric_params`` keeps whatever value the archive gives.

    A ``source_id`` cell that is the zero sentinel (``archive_optional_id``) is the same
    miss only when every other column of the layer is null too (empty, or the zero sentinel
    in another id column). A zero ``source_id`` beside any populated column is refused: a
    row with data and no identity is never read as an absent row.
    """
    columns = TABLE_COLUMNS[LAYER_TABLE[layer]]
    missing = [column for column in columns if f"{prefix}{column}" not in cells]
    if missing:
        raise SchemaValidationError(f"{layer} row lacks pinned column(s) {missing}")
    source_cell = cells[f"{prefix}source_id"]
    if cell_text(source_cell) is None:
        return None
    if is_archive_null_id(source_cell):
        populated = [
            column
            for column in columns
            if column != "source_id"
            and _convert(column, cells[f"{prefix}{column}"], f"{layer}.{column}")[1] is not None
        ]
        if populated:
            raise SchemaValidationError(
                f"{layer}.source_id is the null sentinel {ARCHIVE_NULL_ID_CELL!r} but the row "
                f"carries {len(populated)} populated column(s) {populated[:8]}: not a LEFT "
                "JOIN miss, and not a source"
            )
        return None
    block = dict(
        _convert(column, cells[f"{prefix}{column}"], f"{layer}.{column}") for column in columns
    )
    require_id(block["source_id"], f"{layer}.source_id")
    return block


def layers_from_join_row(cells: Mapping[str, object]) -> dict[str, Any]:
    """``core``, ``consolidated`` and ``flags`` of one row of the layer join."""
    return {
        layer: layer_from_cells(layer, cells, prefix=prefix)
        for layer, prefix in JOIN_PREFIXES.items()
    }


def candidate_inputs(layers: Mapping[str, Any]) -> dict[str, Any]:
    """Stage B inputs of one cone row: core position and motion, the best available G.

    ``G`` is the consolidated ``phot_g_mean_mag`` when the source has one, otherwise the
    core ``raw_g_mean_mag``; its origin is recorded.
    """
    core, consolidated = layers["core"], layers.get("consolidated")
    if core is None or core.get("ra_deg") is None or core.get("dec_deg") is None:
        raise SchemaValidationError("a cone row carries no core position")
    g_mag, origin = None, None
    if consolidated is not None and consolidated.get("phot_g_mean_mag") is not None:
        g_mag, origin = consolidated["phot_g_mean_mag"], "phot_g_mean_mag"
    elif core.get("raw_g_mean_mag") is not None:
        g_mag, origin = core["raw_g_mean_mag"], "raw_g_mean_mag"
    return {
        "source_id": core["source_id"],
        "ref_epoch_yr": core.get("ref_epoch_yr"),
        "ra_deg": core["ra_deg"],
        "dec_deg": core["dec_deg"],
        "pmra_mas_yr": core.get("pmra_mas_yr"),
        "pmdec_mas_yr": core.get("pmdec_mas_yr"),
        "g_mag": g_mag,
        "g_mag_origin": origin,
    }


def bright_inputs(layer: Mapping[str, Any]) -> dict[str, Any]:
    """Stage C inputs of one bright-table row."""
    if layer.get("ra_deg") is None or layer.get("dec_deg") is None:
        raise SchemaValidationError("a bright-table row carries no position")
    return {key: layer.get(key) for key in _BRIGHT_INPUTS}


def edge_from_cells(cells: Mapping[str, object]) -> dict[str, Any]:
    """One ``gaiadr4.dr3_neighbourhood`` row (text cells) as a stored edge.

    The archive's ``angular_distance`` is in milliarcseconds; the unit is attached here,
    at the boundary, and ``bridge_edge`` stores arcseconds.
    """
    distance = cell_float(cells.get("angular_distance"), "angular_distance")
    magnitude = cell_float(cells.get("magnitude_difference"), "magnitude_difference")
    return bridge_edge(
        dr3_source_id=cells.get("dr3_source_id"),
        source_id=cells.get("source_id"),
        angular_distance=None if distance is None else distance * u.mas,
        magnitude_difference=None if magnitude is None else magnitude * u.mag,
        proper_motion_propagation=cell_bool(
            cells.get("proper_motion_propagation"), "proper_motion_propagation"
        ),
        probable_match=cell_bool(cells.get("probable_match"), "probable_match"),
    )


def nss_row(table: str, cells: Mapping[str, object], matched_role: str) -> dict[str, Any]:
    """One matched row of an NSS table, in the shape every NSS table shares.

    ``matched_role`` says which id column named the target: ``primary`` (``source_id``) or
    ``secondary`` (``nss_resolved_pair.source_id_secondary``). Columns a table does not have
    are ``None``. ``separation`` (resolved pairs) is in mas, ``period`` in days. ``cells``
    are raw archive cells: the two nullable ids are decoded with ``archive_optional_id``.
    """
    if table not in NSS_TABLES:
        raise SchemaValidationError(f"unknown NSS table {table!r}")
    if matched_role not in ("primary", "secondary"):
        raise SchemaValidationError("matched_role must be primary or secondary")
    missing = [column for column in TABLE_COLUMNS[table] if column not in cells]
    if missing:
        raise SchemaValidationError(f"{table} row lacks pinned column(s) {missing}")
    what = table.split(".", 1)[1]
    related = cell_text(cells.get("related_sources"))
    if related is not None and len(related) > 2048:
        raise SchemaValidationError(f"{what}.related_sources is longer than 2048 characters")
    solution_type = cell_text(cells.get("solution_type"))
    if solution_type is not None and len(solution_type) > MAX_FLAG_TEXT:
        raise SchemaValidationError(f"{what}.solution_type is not a short label")
    tuwe = cells.get("tuwe") if "tuwe" in cells else cells.get("tuwe_primary")
    return {
        "table": table,
        "matched_role": matched_role,
        "source_id": require_id(cells.get("source_id"), f"{what}.source_id"),
        "source_id_secondary": archive_optional_id(
            cells.get("source_id_secondary"), f"{what}.source_id_secondary"
        ),
        "solution_id": archive_optional_id(cells.get("solution_id"), f"{what}.solution_id"),
        "solution_type": solution_type,
        "parallax_mas": cell_float(cells.get("parallax"), f"{what}.parallax"),
        "parallax_error_mas": cell_float(cells.get("parallax_error"), f"{what}.parallax_error"),
        "period_days": cell_float(cells.get("period"), f"{what}.period"),
        "tuwe": cell_float(tuwe, f"{what}.tuwe"),
        "tuwe_secondary": cell_float(cells.get("tuwe_secondary"), f"{what}.tuwe_secondary"),
        "significance": cell_float(cells.get("significance"), f"{what}.significance"),
        "separation_mas": cell_float(cells.get("separation"), f"{what}.separation"),
        "number_of_pairs": cell_int(cells.get("number_of_pairs"), f"{what}.number_of_pairs"),
        "related_sources": related,
    }


def flag_is_set(value: object) -> bool:
    """A flag-like archive cell that is present and not a zero / false spelling."""
    text = cell_text(value)
    return text is not None and text.lower() not in ("0", "false", "f")


# ============================================================ Stage A: DR3 -> DR4 bridge
def bridge_edge(
    *,
    dr3_source_id: object,
    source_id: object,
    angular_distance: u.Quantity | None,
    magnitude_difference: u.Quantity | None,
    proper_motion_propagation: bool | None,
    probable_match: bool | None,
) -> dict[str, Any]:
    """One ``gaiadr4.dr3_neighbourhood`` row as a stored edge.

    ``angular_distance`` must arrive as a Quantity: the archive column is in **mas**, and
    the caller says so (``value * u.mas``). It is stored in arcsec. A bare float is refused.
    """
    distance = None
    if angular_distance is not None:
        distance = float(
            _quantity(angular_distance, u.arcsec, "angular_distance").to_value(u.arcsec)
        )
    magnitude = None
    if magnitude_difference is not None:
        magnitude = float(
            _quantity(magnitude_difference, u.mag, "magnitude_difference").to_value(u.mag)
        )
    for flag, name in (
        (proper_motion_propagation, "proper_motion_propagation"),
        (probable_match, "probable_match"),
    ):
        if flag is not None and type(flag) is not bool:
            raise SchemaValidationError(f"{name} must be a bool or None")
    return {
        "dr3_source_id": require_id(dr3_source_id, "dr3_neighbourhood.dr3_source_id"),
        "source_id": require_id(source_id, "dr3_neighbourhood.source_id"),
        "angular_distance_arcsec": distance,
        "magnitude_difference_mag": magnitude,
        "proper_motion_propagation": proper_motion_propagation,
        "probable_match": probable_match,
    }


def _edge_key(edge: Mapping[str, Any]) -> tuple[int, int]:
    return (int(edge["dr3_source_id"]), int(edge["source_id"]))


def resolve_stage_a(
    dr3_source_id: str,
    bridge_id_origin: str,
    forward_edges: Sequence[Mapping[str, Any]],
    reverse_edges: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Stage A for one DR3 id: every edge kept, the topology named, the identity resolved.

    ``forward_edges``: the neighbourhood rows whose ``dr3_source_id`` is this id.
    ``reverse_edges``: the rows of *other* DR3 ids that point at one of the same DR4
    sources (reverse multiplicity).

    Topology, from raw multiplicity: ``disappeared`` (1 -> 0), ``one_to_one``, ``split``
    (1 -> many), ``merge`` (many -> 1, judged on the chosen source or, without one, on any
    forward source), ``split_and_merge``.

    Status, from the archive's own ``probable_match`` flag: exactly one probable forward
    edge is ``matched``; two or more are ``ambiguous_match``; edges with none probable are
    ``no_probable_match`` and no edge at all is ``disappeared`` (both go on to Stage B).
    ``dr3_source_id == source_id`` is recorded (``id_changed``), never assumed.
    """
    dr3 = require_id(dr3_source_id, "bridge dr3_source_id")
    if bridge_id_origin not in ("catalog", "known_two_parameter_dr3"):
        raise SchemaValidationError(f"unknown bridge_id_origin {bridge_id_origin!r}")
    forward = sorted((dict(edge) for edge in forward_edges), key=_edge_key)
    if any(require_id(e["dr3_source_id"], "edge dr3_source_id") != dr3 for e in forward):
        raise SchemaValidationError(f"a forward edge of DR3 {dr3} names another DR3 id")
    forward_ids = [require_id(e["source_id"], "edge source_id") for e in forward]
    if len(set(forward_ids)) != len(forward_ids):
        raise SchemaValidationError(f"DR3 {dr3}: a neighbourhood edge is listed twice")
    reverse = sorted((dict(edge) for edge in reverse_edges), key=_edge_key)
    for edge in reverse:
        if require_id(edge["dr3_source_id"], "edge dr3_source_id") == dr3 or (
            require_id(edge["source_id"], "edge source_id") not in forward_ids
        ):
            raise SchemaValidationError(f"DR3 {dr3}: a reverse edge does not belong to it")
    if len({_edge_key(e) for e in reverse}) != len(reverse):
        raise SchemaValidationError(f"DR3 {dr3}: a reverse edge is listed twice")
    probable = [e for e in forward if e["probable_match"] is True]
    chosen = probable[0]["source_id"] if len(probable) == 1 else None
    if not forward:
        status = "disappeared"
    elif not probable:
        status = "no_probable_match"
    elif len(probable) == 1:
        status = "matched"
    else:
        status = "ambiguous_match"
    merged_into = {e["source_id"] for e in reverse}
    is_merge = (chosen in merged_into) if chosen is not None else bool(merged_into)
    if not forward:
        topology = "disappeared"
    elif len(forward) >= 2:
        topology = "split_and_merge" if is_merge else "split"
    else:
        topology = "merge" if is_merge else "one_to_one"
    return {
        "dr3_source_id": dr3,
        "bridge_id_origin": bridge_id_origin,
        "forward_edges": forward,
        "reverse_edges": reverse,
        "n_forward_edges": len(forward),
        "n_probable_forward": len(probable),
        "n_reverse_edges": len(reverse),
        "n_probable_reverse": sum(
            e["probable_match"] is True and e["source_id"] == chosen for e in reverse
        ),
        "status": status,
        "topology": topology,
        "dr4_source_id": chosen,
        "id_changed": None if chosen is None else chosen != dr3,
    }


# ====================================================== Stage B: positional candidates
def _mas_yr(value: float | None) -> u.Quantity | None:
    return None if value is None else value * (u.mas / u.yr)


def positional_candidate(
    target: Mapping[str, Any],
    *,
    source_id: object,
    ref_epoch_yr: float | None,
    ra_deg: float,
    dec_deg: float,
    pmra_mas_yr: float | None,
    pmdec_mas_yr: float | None,
    g_mag: float | None,
    g_mag_origin: str | None,
) -> dict[str, Any]:
    """One DR4 source near a target: back-propagated to J2000.0 and compared with it.

    The proper motion is applied from the row's own ``ref_epoch`` (the nominal 2017.5 when
    the row gives none). Without a finite proper motion the raw epoch separation is kept
    and ``pm_propagated`` is ``False``. ``magnitude_consistent`` is ``None`` when either
    magnitude is unknown: an unknown is not evidence against a match.
    """
    epoch = (ref_epoch_yr if ref_epoch_yr is not None else DR4_REFERENCE_EPOCH.to_value(u.yr)) * (
        u.yr
    )
    ra, dec = ra_deg * u.deg, dec_deg * u.deg
    ra0, dec0 = target["ra_j2000_deg"] * u.deg, target["dec_j2000_deg"] * u.deg
    ra_j, dec_j, propagated = back_propagate(
        ra, dec, _mas_yr(pmra_mas_yr), _mas_yr(pmdec_mas_yr), epoch
    )
    separation = float(angular_separation(ra_j, dec_j, ra0, dec0).to_value(u.arcsec))
    vmag = target.get("vmag")
    delta = None if g_mag is None or vmag is None else g_mag - vmag
    consistent = None if delta is None else bool(abs(delta) <= MAGNITUDE_TOLERANCE.to_value(u.mag))
    return {
        "source_id": require_id(source_id, "candidate source_id"),
        "ref_epoch_yr": ref_epoch_yr,
        "ra_deg": ra_deg,
        "dec_deg": dec_deg,
        "pmra_mas_yr": pmra_mas_yr,
        "pmdec_mas_yr": pmdec_mas_yr,
        "g_mag": g_mag,
        "g_mag_origin": g_mag_origin,
        "pm_propagated": propagated,
        "ra_j2000_deg": float(ra_j.to_value(u.deg)),
        "dec_j2000_deg": float(dec_j.to_value(u.deg)),
        "separation_epoch_arcsec": float(angular_separation(ra, dec, ra0, dec0).to_value(u.arcsec)),
        "separation_j2000_arcsec": separation,
        "g_minus_v_mag": delta,
        "magnitude_consistent": consistent,
        "plausible": bool(
            separation <= MATCH_RADIUS.to_value(u.arcsec) and consistent is not False
        ),
    }


_CANDIDATE_INPUTS = (
    "source_id",
    "ref_epoch_yr",
    "ra_deg",
    "dec_deg",
    "pmra_mas_yr",
    "pmdec_mas_yr",
    "g_mag",
    "g_mag_origin",
)


def _by_separation(row: Mapping[str, Any]) -> tuple[float, int]:
    return (row["separation_j2000_arcsec"], int(row["source_id"]))


def resolve_stage_b(
    target: Mapping[str, Any],
    cone_rows: Sequence[Mapping[str, Any]],
    *,
    cone_radius: u.Quantity,
    escalated: bool,
    n_cone_rows: int | None = None,
    cone_source_ids_sha256: str | None = None,
) -> dict[str, Any]:
    """Stage B for one target: every DR4 source of its search cone, matched at J2000.0.

    ``cone_rows`` carry the candidate inputs (``source_id``, ``ref_epoch_yr``, ``ra_deg``,
    ``dec_deg``, ``pmra_mas_yr``, ``pmdec_mas_yr``, ``g_mag``, ``g_mag_origin``). All of them
    are propagated; the record keeps those within ``CANDIDATE_RECORD_RADIUS`` of the target
    at J2000.0 (every plausible primary is inside ``MATCH_RADIUS``, so none is dropped),
    sorted by separation. The whole cone is bound by its row count and the SHA-256 of its
    sorted source ids; when re-deriving a stored record these two are passed in.

    One plausible candidate is ``matched``, several are ``ambiguous_match``, none is
    ``unmatched``.
    """
    radius = float(_quantity(cone_radius, u.arcsec, "cone_radius").to_value(u.arcsec))
    candidates = [
        positional_candidate(target, **{key: row.get(key) for key in _CANDIDATE_INPUTS})
        for row in cone_rows
    ]
    ids = [c["source_id"] for c in candidates]
    if len(set(ids)) != len(ids):
        raise SchemaValidationError(f"{target['target_name']}: a cone source is listed twice")
    kept = sorted(
        (
            c
            for c in candidates
            if c["separation_j2000_arcsec"] <= CANDIDATE_RECORD_RADIUS.to_value(u.arcsec)
        ),
        key=_by_separation,
    )
    plausible = [c for c in kept if c["plausible"]]
    status = "matched" if len(plausible) == 1 else "ambiguous_match" if plausible else "unmatched"
    return {
        "cone_radius_arcsec": radius,
        "escalated": bool(escalated),
        "n_cone_rows": len(candidates) if n_cone_rows is None else int(n_cone_rows),
        "cone_source_ids_sha256": (
            canonical_sha256(sorted(ids, key=int))
            if cone_source_ids_sha256 is None
            else cone_source_ids_sha256
        ),
        "candidates": kept,
        "n_plausible": len(plausible),
        "status": status,
        "dr4_source_id": plausible[0]["source_id"] if status == "matched" else None,
    }


# ========================================================= Stage C: bright-star table
_BRIGHT_INPUTS = (
    "source_id",
    "matched_source_id",
    "ref_epoch_yr",
    "ra_deg",
    "dec_deg",
    "pmra_mas_yr",
    "pmdec_mas_yr",
)


def resolve_stage_c(
    target: Mapping[str, Any],
    bright_rows: Sequence[Mapping[str, Any]],
    resolved_source_id: str | None,
) -> dict[str, Any]:
    """Stage C for one target against ``gaiadr4.bright_source_astrometry``.

    A bright row is linked **by id** when its ``matched_source_id`` or its own
    ``source_id`` is the DR4 source Stage A or B resolved. Otherwise it can match **by
    position** (back-propagated to J2000.0, within ``MATCH_RADIUS``) when the catalog V is at
    or below ``BRIGHT_VMAG``: the table holds the brightest stars only, so a faint target
    near one is not it. The table carries no magnitude, so there is no magnitude test.

    The record keeps the id-linked rows and every row within ``CANDIDATE_RECORD_RADIUS``.
    """
    ra0, dec0 = target["ra_j2000_deg"] * u.deg, target["dec_j2000_deg"] * u.deg
    vmag = target.get("vmag")
    bright_enough = vmag is not None and vmag <= BRIGHT_VMAG
    kept = []
    for row in bright_rows:
        source_id = require_id(row.get("source_id"), "bright source_id")
        matched = optional_id(row.get("matched_source_id"), "bright matched_source_id")
        epoch = row.get("ref_epoch_yr")
        ra_j, dec_j, propagated = back_propagate(
            row["ra_deg"] * u.deg,
            row["dec_deg"] * u.deg,
            _mas_yr(row.get("pmra_mas_yr")),
            _mas_yr(row.get("pmdec_mas_yr")),
            (epoch if epoch is not None else DR4_REFERENCE_EPOCH.to_value(u.yr)) * u.yr,
        )
        separation = float(angular_separation(ra_j, dec_j, ra0, dec0).to_value(u.arcsec))
        id_linked = resolved_source_id is not None and resolved_source_id in (source_id, matched)
        if not id_linked and separation > CANDIDATE_RECORD_RADIUS.to_value(u.arcsec):
            continue
        kept.append(
            {
                "source_id": source_id,
                "matched_source_id": matched,
                "ref_epoch_yr": epoch,
                "ra_deg": row["ra_deg"],
                "dec_deg": row["dec_deg"],
                "pmra_mas_yr": row.get("pmra_mas_yr"),
                "pmdec_mas_yr": row.get("pmdec_mas_yr"),
                "pm_propagated": propagated,
                "separation_j2000_arcsec": separation,
                "id_linked": id_linked,
                "positional": bool(bright_enough and separation <= MATCH_RADIUS.to_value(u.arcsec)),
            }
        )
    kept.sort(key=_by_separation)
    linked = [c for c in kept if c["id_linked"]]
    positional = [c for c in kept if c["positional"]]
    if len(linked) == 1:
        status, chosen = "matched_by_id", linked[0]
    elif len(linked) > 1:
        status, chosen = "ambiguous", None
    elif len(positional) == 1:
        status, chosen = "matched_by_position", positional[0]
    elif positional:
        status, chosen = "ambiguous", None
    else:
        status, chosen = "none", None
    return {
        "candidates": kept,
        "status": status,
        "bright_source_id": chosen["source_id"] if chosen else None,
        "matched_source_id": chosen["matched_source_id"] if chosen else None,
    }


# ============================================================== identity ladder
def resolve_ladder(
    stage_a: Mapping[str, Any] | None, stage_b: Mapping[str, Any] | None
) -> tuple[str, str | None, str | None]:
    """``(status, stage, dr4_source_id)`` after Stages A and B (before the bright table)."""
    if stage_a is not None and stage_a["status"] == "matched":
        return "matched", "A", stage_a["dr4_source_id"]
    if stage_a is not None and stage_a["status"] == "ambiguous_match":
        return "ambiguous_match", "A", None
    if stage_b is None:
        return "unmatched", None, None
    if stage_b["status"] == "matched":
        return "matched", "B", stage_b["dr4_source_id"]
    if stage_b["status"] == "ambiguous_match":
        return "ambiguous_match", "B", None
    return "unmatched", None, None


def needs_stage_b(stage_a: Mapping[str, Any] | None) -> bool:
    """Stage B runs for a target with no DR3 id, a disappearance, or no probable edge."""
    return stage_a is None or stage_a["status"] in ("disappeared", "no_probable_match")


def resolve_identity(
    stage_a: Mapping[str, Any] | None,
    stage_b: Mapping[str, Any] | None,
    stage_c: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """The target's final DR4 identity.

    ``dr4_source_id`` names the identity; ``layer_source_id`` is the id whose rows in
    ``all_source_astrometry`` / ``gaia_source`` / ``all_source_flags`` belong to it (for a
    Stage C identity, the bright row's ``matched_source_id``, which may be absent). An
    ambiguity in Stage A or B is never overruled by the bright table.
    """
    if needs_stage_b(stage_a) != (stage_b is not None):
        raise SchemaValidationError(
            "Stage B runs exactly when Stage A resolved nothing (no DR3 id, a disappearance, "
            "or no probable edge)"
        )
    status, stage, source_id = resolve_ladder(stage_a, stage_b)
    layer_id = source_id
    c_status = stage_c["status"] if stage_c is not None else "none"
    if status == "unmatched" and c_status == "matched_by_position":
        status, stage = "matched", "C"
        source_id = stage_c["bright_source_id"]
        layer_id = stage_c["matched_source_id"]
    return {
        "identity_status": status,
        "resolution_stage": stage,
        "dr4_source_id": source_id,
        "layer_source_id": layer_id if status == "matched" else None,
        "bright_source_id": (
            stage_c["bright_source_id"]
            if status == "matched" and c_status in ("matched_by_id", "matched_by_position")
            else None
        ),
    }


def identity_source_ids(identity: Mapping[str, Any]) -> tuple[str, ...]:
    """Every DR4 id that belongs to an established identity (for the NSS lookups)."""
    if identity["identity_status"] != "matched":
        return ()
    ids = (identity["dr4_source_id"], identity["layer_source_id"], identity["bright_source_id"])
    return tuple(dict.fromkeys(i for i in ids if i is not None))


# ====================================================== distance and classification
def _usable(layer: Mapping[str, Any] | None) -> tuple[bool, float | None]:
    """``(usable, snr)`` of one astrometric layer under the frozen parallax rule."""
    if layer is None:
        return False, None
    plx, err = layer.get("parallax_mas"), layer.get("parallax_error_mas")
    if plx is None or err is None or not (math.isfinite(plx) and math.isfinite(err)):
        return False, None
    if err <= 0.0:
        return False, None
    snr = parallax_snr(plx * u.mas, err * u.mas)
    return plx > 0.0 and snr >= MIN_PARALLAX_SNR, snr


def select_basis(dr4: Mapping[str, Any]) -> str | None:
    """The declared DR4 astrometric basis: consolidated if present, else core, else bright."""
    return next((name for name in BASIS_PRIORITY if dr4.get(name) is not None), None)


def nss_evidence(dr4: Mapping[str, Any], nss: Sequence[Mapping[str, Any]]) -> bool:
    """A matched row in any NSS table, or a non-zero ``all_source_flags.non_single_star``."""
    return bool(nss) or flag_is_set((dr4.get("flags") or {}).get("non_single_star"))


def identity_position_check(
    target: Mapping[str, Any], dr4: Mapping[str, Any]
) -> tuple[str | None, float | None]:
    """``(layer, separation)`` of the resolved source from the catalog position at J2000.0.

    The first layer with a position (core, consolidated, bright) is back-propagated from
    its own ``ref_epoch`` and compared with the overlay-corrected catalog position. For an
    identity bridged by id (Stage A) this is an independent check of the bridge; for a
    positional identity it repeats the match.
    """
    for name in ("core", "consolidated", "bright"):
        layer = dr4.get(name)
        if layer is None or layer.get("ra_deg") is None or layer.get("dec_deg") is None:
            continue
        epoch = layer.get("ref_epoch_yr")
        ra_j, dec_j, _ = back_propagate(
            layer["ra_deg"] * u.deg,
            layer["dec_deg"] * u.deg,
            _mas_yr(layer.get("pmra_mas_yr")),
            _mas_yr(layer.get("pmdec_mas_yr")),
            (epoch if epoch is not None else DR4_REFERENCE_EPOCH.to_value(u.yr)) * u.yr,
        )
        separation = angular_separation(
            ra_j, dec_j, target["ra_j2000_deg"] * u.deg, target["dec_j2000_deg"] * u.deg
        )
        return name, float(separation.to_value(u.arcsec))
    return None, None


def derive_result(
    target: Mapping[str, Any],
    baseline: Mapping[str, Any],
    identity: Mapping[str, Any],
    dr4: Mapping[str, Any],
    nss: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Distance, zero-point sensitivity, EIRP ratio and ``outcome_class`` of one target.

    ``outcome_class``, first rule that applies:

    1. ``ambiguous_match`` / ``unmatched``: no established identity;
    2. ``no_usable_parallax``: identity established, but the basis layer fails the parallax
       rule (the pinned legacy distance is kept);
    3. ``first_gaia_parallax``: the baseline distance was the legacy one, so the DR4
       parallax is this target's first Gaia distance on the desk. It is never a DR3 -> DR4
       jump, whatever its EIRP ratio;
    4. no major EIRP shift (ratio strictly between 1/2 and 2): ``unchanged``;
    5. a major shift with NSS evidence: ``model_change_nss``;
    6. a major shift on the consolidated basis that the core solution alone does not
       show: ``origin_change_consolidated_vs_core``;
    7. otherwise ``measurement_shift``.

    ``d_dr4_pc`` and the EIRP ratio exist only when a DR4 inverse-parallax distance does;
    a legacy fallback is not a DR4 distance and is never compared as one.
    """
    established = identity["identity_status"] == "matched"
    position_layer, position_separation = (
        identity_position_check(target, dr4) if established else (None, None)
    )
    basis = select_basis(dr4) if established else None
    layer = dr4.get(basis) if basis else None
    usable, snr = _usable(layer)
    plx = layer.get("parallax_mas") if layer else None
    err = layer.get("parallax_error_mas") if layer else None
    d_old = float(baseline["dist_pc"])
    legacy = baseline["dist_legacy_pc"] if baseline.get("dist_legacy_pc") is not None else d_old
    d_dr4 = float(inverse_parallax_distance(plx * u.mas).to_value(u.pc)) if usable else None

    bias = layer.get("tentative_parallax_bias_mas") if layer else None
    d_bias = None
    if established and bias is not None and math.isfinite(bias) and snr is not None:
        corrected = plx - bias
        if corrected > 0.0 and parallax_snr(corrected * u.mas, err * u.mas) >= MIN_PARALLAX_SNR:
            d_bias = float(inverse_parallax_distance(corrected * u.mas).to_value(u.pc))

    ratio = None if d_dr4 is None else eirp_ratio(d_dr4 * u.pc, d_old * u.pc)
    major = ratio is not None and is_major_eirp_shift(ratio)
    jump = ratio is not None and is_hip1692_class_jump(ratio)

    shift_sigma = None
    plx3, err3 = baseline.get("gaia_parallax_mas"), baseline.get("gaia_parallax_err_mas")
    if plx is not None and err is not None and plx3 is not None and err3 is not None:
        spread = math.hypot(err, err3)
        shift_sigma = abs(plx - plx3) / spread if spread > 0.0 else None

    core, consolidated = dr4.get("core"), dr4.get("consolidated")
    differs = None
    if established and core is not None and consolidated is not None:
        differs = (core.get("parallax_mas"), core.get("parallax_error_mas")) != (
            consolidated.get("parallax_mas"),
            consolidated.get("parallax_error_mas"),
        )
    core_usable, _ = _usable(core) if established else (False, None)
    core_d = (
        float(inverse_parallax_distance(core["parallax_mas"] * u.mas).to_value(u.pc))
        if core_usable
        else None
    )
    core_ratio = None if core_d is None else eirp_ratio(core_d * u.pc, d_old * u.pc)
    alternatives = (
        [name for name in BASIS_PRIORITY if name != basis and _usable(dr4.get(name))[0]]
        if established
        else []
    )
    has_nss = established and nss_evidence(dr4, nss)

    baseline_source = str(baseline["dist_source"])
    if not established:
        outcome = identity["identity_status"]
    elif d_dr4 is None:
        outcome = "no_usable_parallax"
    elif baseline_source != BASELINE_DR3_PARALLAX:
        outcome = "first_gaia_parallax"
    elif not major:
        outcome = "unchanged"
    elif has_nss:
        outcome = "model_change_nss"
    elif basis == "consolidated" and core_ratio is not None and not is_major_eirp_shift(core_ratio):
        outcome = "origin_change_consolidated_vs_core"
    else:
        outcome = "measurement_shift"
    return {
        "dr4_basis": basis,
        "dr4_basis_table": BASIS_TABLE[basis] if basis else None,
        "parallax_mas": plx if established else None,
        "parallax_error_mas": err if established else None,
        "parallax_snr": snr if established else None,
        "d_dr4_pc": d_dr4,
        "dr4_dist_source": DR4_DISTANCE_SOURCE if d_dr4 is not None else LEGACY_FALLBACK,
        "dr4_adopted_dist_pc": d_dr4 if d_dr4 is not None else float(legacy),
        "tentative_parallax_bias_mas": bias if established else None,
        "d_dr4_bias_corrected_pc": d_bias,
        "d_old_pc": d_old,
        "baseline_dist_source": baseline_source,
        "eirp_ratio_dr4_vs_baseline": ratio,
        "is_major_eirp_shift": major,
        "is_hip1692_class_jump": jump,
        "parallax_shift_sigma_vs_dr3": shift_sigma if established else None,
        "consolidated_differs_from_core": differs,
        "d_dr4_core_pc": core_d,
        "eirp_ratio_core_vs_baseline": core_ratio,
        "alternative_usable_layers": alternatives,
        "has_nss_evidence": has_nss,
        "n_nss_rows": len(nss) if established else 0,
        "position_layer": position_layer,
        "identity_position_separation_arcsec": position_separation,
        "identity_position_consistent": (
            None
            if position_separation is None
            else bool(position_separation <= MATCH_RADIUS.to_value(u.arcsec))
        ),
        "outcome_class": outcome,
    }


# ================================================================ per-target record
_LAYER_ID_FIELDS = {
    "core": ("source_id", "solution_id", "astrometric_duplicate_source_id"),
    "consolidated": ("source_id", "solution_id", "winning_source_id_astro"),
    "bright": ("source_id", "solution_id", "matched_source_id"),
    "flags": ("source_id",),
}
_NSS_ID_FIELDS = ("source_id", "source_id_secondary", "solution_id")


def _check_layer_ids(dr4: Mapping[str, Any], nss: Sequence[Mapping[str, Any]], name: str) -> None:
    """Refuse a layer or NSS row whose ids or boolean flags are not in their stored form."""
    for layer, fields in _LAYER_ID_FIELDS.items():
        block = dr4.get(layer)
        if block is None:
            continue
        require_id(block.get("source_id"), f"{name} dr4.{layer}.source_id")
        for field in fields[1:]:
            optional_id(block.get(field), f"{name} dr4.{layer}.{field}")
        for field in BOOL_FLAG_COLUMNS:
            optional_bool_flag(block.get(field), f"{name} dr4.{layer}.{field}")
    for row in nss:
        if row.get("table") not in NSS_TABLES:
            raise SchemaValidationError(f"{name}: unknown NSS table {row.get('table')!r}")
        if row.get("matched_role") not in ("primary", "secondary"):
            raise SchemaValidationError(f"{name}: NSS matched_role must be primary or secondary")
        require_id(row.get("source_id"), f"{name} nss.source_id")
        for field in _NSS_ID_FIELDS[1:]:
            optional_id(row.get(field), f"{name} nss.{field}")


# The order of a target's NSS rows in a record: every field of an ``nss_row``, most
# identifying first. ``solution_id`` names a pipeline run, not a row (one value per table),
# so a source with several solutions in one table ties on the first four fields, and two
# mirrors return such rows in different orders. The key therefore goes on through every
# remaining field: two rows that still compare equal are the same row, and the stored order
# never depends on the order an archive returned.
NSS_ORDER_FIELDS: tuple[str, ...] = (
    "table",
    "solution_id",
    "source_id",
    "matched_role",
    "solution_type",
    "source_id_secondary",
    "period_days",
    "significance",
    "separation_mas",
    "parallax_mas",
    "parallax_error_mas",
    "tuwe",
    "tuwe_secondary",
    "number_of_pairs",
    "related_sources",
)


def _nss_key(row: Mapping[str, Any]) -> tuple:
    """Total order key of one NSS row: a null sorts before any value of its field."""
    return tuple((row.get(field) is not None, row.get(field)) for field in NSS_ORDER_FIELDS)


def order_nss_rows(nss: Sequence[Mapping[str, Any]], name: str = "target") -> list[dict[str, Any]]:
    """A target's NSS rows in the canonical order of a record (``NSS_ORDER_FIELDS``).

    Deterministic and total: the result is the same list whatever order the rows arrive
    in. Ids compare as the decimal strings they are stored as. A field that holds a string
    in one row and a number in another cannot be ordered and is refused.
    """
    try:
        return sorted((dict(row) for row in nss), key=_nss_key)
    except TypeError as exc:
        raise SchemaValidationError(
            f"{name}: NSS rows with fields of mixed types cannot be ordered ({exc})"
        ) from None


def build_target_record(
    target: Mapping[str, Any],
    baseline: Mapping[str, Any],
    *,
    stage_a: Mapping[str, Any] | None,
    stage_b: Mapping[str, Any] | None,
    stage_c: Mapping[str, Any] | None,
    dr4: Mapping[str, Any],
    nss: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """One per-target record of the overlay, every derived field computed here.

    ``stage_a`` / ``stage_b`` / ``stage_c`` are the blocks of ``resolve_stage_*``; ``dr4``
    holds the ``core``, ``flags``, ``consolidated`` and ``bright`` layers (``None`` when
    the source has no such row); ``nss`` the matched rows of the six NSS tables.

    The layers must belong to the resolved identity: a row of another source is a
    ``ProvenanceError``, and so is any layer attached to an unresolved target.
    """
    name = str(target["target_name"])
    identity = resolve_identity(stage_a, stage_b, stage_c)
    layers = {
        key: (dict(dr4[key]) if dr4.get(key) is not None else None) for key in _LAYER_ID_FIELDS
    }
    _check_layer_ids(layers, nss, name)
    rows = order_nss_rows(nss, name)
    owned = set(identity_source_ids(identity))
    if identity["identity_status"] != "matched":
        if any(layer is not None for layer in layers.values()) or rows:
            raise ProvenanceError(f"{name}: DR4 rows attached to a target with no identity")
    else:
        for key in ("core", "consolidated", "flags"):
            layer = layers[key]
            if layer is not None and layer["source_id"] != identity["layer_source_id"]:
                raise ProvenanceError(f"{name}: dr4.{key} is a row of another source")
        bright = layers["bright"]
        if bright is not None and bright["source_id"] != identity["bright_source_id"]:
            raise ProvenanceError(f"{name}: dr4.bright is a row of another source")
        for row in rows:
            key = "source_id_secondary" if row["matched_role"] == "secondary" else "source_id"
            if row.get(key) not in owned:
                raise ProvenanceError(f"{name}: an NSS row does not name the resolved source")
    return {
        **{key: target[key] for key in _TARGET_FIELDS},
        "baseline": {key: baseline[key] for key in _BASELINE_FIELDS},
        "stage_a": None if stage_a is None else dict(stage_a),
        "stage_b": None if stage_b is None else dict(stage_b),
        "stage_c": None if stage_c is None else dict(stage_c),
        "identity": identity,
        "dr4": layers,
        "nss": rows,
        "result": derive_result(target, baseline, identity, layers, rows),
    }


_TARGET_FIELDS = (
    "target_index",
    "target_name",
    "catalog_ra_deg",
    "catalog_dec_deg",
    "ra_j2000_deg",
    "dec_j2000_deg",
    "pointing_corrected",
    "vmag",
    "sentinel_role",
)
_BASELINE_FIELDS = (
    "gaia_dr3_source_id",
    "gaia_parallax_mas",
    "gaia_parallax_err_mas",
    "gaia_ruwe",
    "dist_pc",
    "dist_source",
    "dist_legacy_pc",
)


def rebuild_target_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Re-derive one stored record from its stored inputs alone.

    Inputs: the target and baseline blocks, the raw edges of Stage A, the candidate rows of
    Stages B and C, the DR4 layers and the NSS rows. Everything else (edge counts,
    statuses, topology, back-propagated positions, separations, plausibility, the identity,
    every distance, ratio, flag and ``outcome_class``) is computed again.
    """
    target = {key: record[key] for key in _TARGET_FIELDS}
    stored_a, stored_b, stored_c = (
        record.get("stage_a"),
        record.get("stage_b"),
        record.get("stage_c"),
    )
    stage_a = (
        None
        if stored_a is None
        else resolve_stage_a(
            stored_a["dr3_source_id"],
            stored_a["bridge_id_origin"],
            [_raw_edge(e) for e in stored_a["forward_edges"]],
            [_raw_edge(e) for e in stored_a["reverse_edges"]],
        )
    )
    stage_b = (
        None
        if stored_b is None
        else resolve_stage_b(
            target,
            stored_b["candidates"],
            cone_radius=stored_b["cone_radius_arcsec"] * u.arcsec,
            escalated=stored_b["escalated"],
            n_cone_rows=stored_b["n_cone_rows"],
            cone_source_ids_sha256=stored_b["cone_source_ids_sha256"],
        )
    )
    _, _, resolved = resolve_ladder(stage_a, stage_b)
    stage_c = (
        None
        if stored_c is None
        else resolve_stage_c(
            target,
            [{key: row.get(key) for key in _BRIGHT_INPUTS} for row in stored_c["candidates"]],
            resolved,
        )
    )
    return build_target_record(
        target,
        record["baseline"],
        stage_a=stage_a,
        stage_b=stage_b,
        stage_c=stage_c,
        dr4=record["dr4"],
        nss=record["nss"],
    )


def _raw_edge(edge: Mapping[str, Any]) -> dict[str, Any]:
    """A stored edge passed back through ``bridge_edge`` (ids and units re-checked)."""
    distance, magnitude = edge.get("angular_distance_arcsec"), edge.get("magnitude_difference_mag")
    return bridge_edge(
        dr3_source_id=edge.get("dr3_source_id"),
        source_id=edge.get("source_id"),
        angular_distance=None if distance is None else distance * u.arcsec,
        magnitude_difference=None if magnitude is None else magnitude * u.mag,
        proper_motion_propagation=edge.get("proper_motion_propagation"),
        probable_match=edge.get("probable_match"),
    )


# ============================================================= summary and sentinels
def _count(values: Sequence[object], keys: Sequence[str]) -> dict[str, int]:
    counter = Counter(values)
    return {key: int(counter.get(key, 0)) for key in keys}


def summarize(targets: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Every count of the overlay, from the per-target records alone."""
    results = [t["result"] for t in targets]
    identities = [t["identity"] for t in targets]
    stage_a = [t["stage_a"] for t in targets if t["stage_a"] is not None]
    stage_b = [t["stage_b"] for t in targets if t["stage_b"] is not None]
    dr3_base = [r for r in results if r["baseline_dist_source"] == BASELINE_DR3_PARALLAX]
    legacy_base = [r for r in results if r["baseline_dist_source"] != BASELINE_DR3_PARALLAX]
    resolved = [i["dr4_source_id"] for i in identities if i["identity_status"] == "matched"]
    shared = sorted((sid for sid, n in Counter(resolved).items() if n > 1), key=int)
    layers = [t["dr4"] for t in targets]
    return {
        "n_targets": len(targets),
        "n_distinct_targets": len({t["target_name"] for t in targets}),
        "n_pointing_corrected": sum(bool(t["pointing_corrected"]) for t in targets),
        "n_bridge_dr3_ids": len(stage_a),
        "n_bridge_known_two_parameter": sum(
            a["bridge_id_origin"] == "known_two_parameter_dr3" for a in stage_a
        ),
        "n_positional_searches": len(stage_b),
        "n_escalated_cones": sum(bool(b["escalated"]) for b in stage_b),
        "identity_status": _count([i["identity_status"] for i in identities], IDENTITY_STATUSES),
        "resolution_stage": _count(
            [i["resolution_stage"] or "none" for i in identities], ("A", "B", "C", "none")
        ),
        "stage_a_status": _count([a["status"] for a in stage_a], STAGE_A_STATUSES),
        "stage_a_topology": _count([a["topology"] for a in stage_a], STAGE_A_TOPOLOGIES),
        "n_dr4_id_changed": sum(a["id_changed"] is True for a in stage_a),
        "stage_b_status": _count([b["status"] for b in stage_b], STAGE_B_STATUSES),
        "stage_c_status": _count(
            [(t["stage_c"] or {}).get("status", "none") for t in targets], STAGE_C_STATUSES
        ),
        "n_shared_dr4_source_ids": len(shared),
        "shared_dr4_source_ids": shared,
        "outcome_class": _count([r["outcome_class"] for r in results], OUTCOME_CLASSES),
        "dr4_basis": _count([r["dr4_basis"] or "none" for r in results], (*BASIS_PRIORITY, "none")),
        "dr4_dist_source": _count(
            [r["dr4_dist_source"] for r in results], (DR4_DISTANCE_SOURCE, LEGACY_FALLBACK)
        ),
        "n_core_only": sum(
            layer["core"] is not None and layer["consolidated"] is None for layer in layers
        ),
        "n_basis_ruwe_null": sum(
            r["dr4_basis"] is not None and t["dr4"][r["dr4_basis"]].get("ruwe") is None
            for t, r in zip(targets, results, strict=True)
        ),
        "n_with_nss_evidence": sum(bool(r["has_nss_evidence"]) for r in results),
        "n_nss_rows": sum(len(t["nss"]) for t in targets),
        "n_bias_corrected": sum(r["d_dr4_bias_corrected_pc"] is not None for r in results),
        "n_consolidated_differs_from_core": sum(
            r["consolidated_differs_from_core"] is True for r in results
        ),
        "n_identity_position_inconsistent": sum(
            r["identity_position_consistent"] is False for r in results
        ),
        "n_legacy_fallback_with_usable_alternative_layer": sum(
            r["dr4_dist_source"] == LEGACY_FALLBACK and bool(r["alternative_usable_layers"])
            for r in results
        ),
        "dr3_parallax_baseline": {
            "n_targets": len(dr3_base),
            "n_with_dr4_distance": sum(r["d_dr4_pc"] is not None for r in dr3_base),
            "n_major_eirp_shift": sum(bool(r["is_major_eirp_shift"]) for r in dr3_base),
            "n_hip1692_class_jump": sum(bool(r["is_hip1692_class_jump"]) for r in dr3_base),
        },
        "legacy_distance_baseline": {
            "n_targets": len(legacy_base),
            "n_with_dr4_distance": sum(r["d_dr4_pc"] is not None for r in legacy_base),
            "n_major_eirp_shift": sum(bool(r["is_major_eirp_shift"]) for r in legacy_base),
            "n_hip1692_class_jump": sum(bool(r["is_hip1692_class_jump"]) for r in legacy_base),
        },
    }


def control_summary(targets: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The known-identity position control (the spec's recovery control).

    Every target whose identity was bridged by its Gaia DR3 id (Stage A) and whose DR4
    source has a position is a control: its identity is known without using the sky
    position. It is recovered when that DR4 position, back-propagated to J2000.0, lies
    within ``MATCH_RADIUS`` of the overlay-corrected catalog position. The control tests
    what the positional stages rely on (the catalog epoch, the proper-motion propagation,
    the match radius) on stars whose answer is known. Nothing is injected.
    """
    controls = [
        t["result"]["identity_position_consistent"]
        for t in targets
        if t["identity"]["resolution_stage"] == "A"
        and t["result"]["identity_position_consistent"] is not None
    ]
    recovered = sum(bool(c) for c in controls)
    rate = recovered / len(controls) if controls else None
    return {
        "n_controls": len(controls),
        "n_controls_recovered": recovered,
        "recovery_rate": rate,
        "min_controls": MIN_POSITION_CONTROLS,
        "min_recovery_rate": MIN_POSITION_CONTROL_RECOVERY,
        "controls_passed": (
            len(controls) >= MIN_POSITION_CONTROLS
            and rate is not None
            and rate >= MIN_POSITION_CONTROL_RECOVERY
        ),
    }


def decide(summary: Mapping[str, Any], controls: Mapping[str, Any]) -> dict[str, Any]:
    """The frozen decision rule, from the summary counts and the control alone.

    ``inconclusive`` when the position control failed (no finding is reported);
    ``underpowered`` when too few identities are established or too few targets with a DR3
    parallax distance have a DR4 distance; otherwise ``qualified_null`` when no such target
    shows a major EIRP shift, and ``qualified_failed_screen`` when at least one does.
    """
    n_established = int(summary["identity_status"]["matched"])
    n_evaluable = int(summary["dr3_parallax_baseline"]["n_with_dr4_distance"])
    n_shifted = int(summary["dr3_parallax_baseline"]["n_major_eirp_shift"])
    if not controls["controls_passed"]:
        outcome = "inconclusive"
    elif n_established < MIN_ESTABLISHED_IDENTITIES or n_evaluable < MIN_EVALUABLE_DR3_BASELINE:
        outcome = "underpowered"
    elif n_shifted == 0:
        outcome = "qualified_null"
    else:
        outcome = "qualified_failed_screen"
    return {
        "outcome": outcome,
        "n_established_identities": n_established,
        "min_established_identities": MIN_ESTABLISHED_IDENTITIES,
        "n_evaluable_dr3_baseline": n_evaluable,
        "min_evaluable_dr3_baseline": MIN_EVALUABLE_DR3_BASELINE,
        "n_major_eirp_shift_dr3_baseline": n_shifted,
        "controls_passed": bool(controls["controls_passed"]),
    }


def sentinel_verdict(role: str, outcome_class: str) -> str:
    """The verdict of one sentinel, from its role and its ``outcome_class`` only.

    The reference target confirms or revises its DR3 distance; a graduation sentinel
    either gains its first Gaia distance or does not.
    """
    if role not in SENTINEL_ROLE_ORDER:
        raise SchemaValidationError(f"unknown sentinel role {role!r}")
    if role == ROLE_DISTANCE_REFERENCE:
        if outcome_class == "unchanged":
            return "dr3_distance_confirmed"
        if outcome_class in (
            "measurement_shift",
            "model_change_nss",
            "origin_change_consolidated_vs_core",
        ):
            return "dr3_distance_revised"
        return "not_evaluable"
    return (
        "graduated_to_dr4_parallax" if outcome_class == "first_gaia_parallax" else "not_graduated"
    )


def sentinel_audit(targets: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One row per target record that carries a ``sentinel_role``.

    Ordered by role (reference, two-parameter, legacy fallback), then by catalog order.
    The roles are the records' own: no name table is consulted.
    """
    marked = [t for t in targets if t.get("sentinel_role") is not None]
    for record in marked:
        if record["sentinel_role"] not in SENTINEL_ROLE_ORDER:
            raise SchemaValidationError(f"unknown sentinel role {record['sentinel_role']!r}")
    marked.sort(key=lambda t: (SENTINEL_ROLE_ORDER.index(t["sentinel_role"]), t["target_index"]))
    rows = []
    for record in marked:
        role = record["sentinel_role"]
        result, stage_a = record["result"], record["stage_a"]
        rows.append(
            {
                "target_name": record["target_name"],
                "role": role,
                "dr3_source_id": stage_a["dr3_source_id"] if stage_a else None,
                "identity_status": record["identity"]["identity_status"],
                "resolution_stage": record["identity"]["resolution_stage"],
                "dr4_source_id": record["identity"]["dr4_source_id"],
                "outcome_class": result["outcome_class"],
                "verdict": sentinel_verdict(role, result["outcome_class"]),
                "d_old_pc": result["d_old_pc"],
                "d_dr4_pc": result["d_dr4_pc"],
                "eirp_ratio_dr4_vs_baseline": result["eirp_ratio_dr4_vs_baseline"],
            }
        )
    return rows


def frozen_rules() -> dict[str, Any]:
    """The frozen numeric rules of this kernel, as the mission spec and the overlay record them."""
    return {
        "rule_version": RULE_VERSION,
        "target_epoch": f"J{TARGET_EPOCH.to_value(u.yr):.1f}",
        "match_radius_arcsec": float(MATCH_RADIUS.to_value(u.arcsec)),
        "cone_radius_arcsec": float(CONE_RADIUS.to_value(u.arcsec)),
        "escalated_cone_radius_arcsec": float(ESCALATED_CONE_RADIUS.to_value(u.arcsec)),
        "candidate_record_radius_arcsec": float(CANDIDATE_RECORD_RADIUS.to_value(u.arcsec)),
        "magnitude_tolerance_mag": float(MAGNITUDE_TOLERANCE.to_value(u.mag)),
        "bright_vmag": BRIGHT_VMAG,
        "min_parallax_snr": MIN_PARALLAX_SNR,
        "major_eirp_ratio": MAJOR_EIRP_RATIO,
        "hip1692_class_eirp_ratio": HIP1692_CLASS_EIRP_RATIO,
        "min_position_controls": MIN_POSITION_CONTROLS,
        "min_position_control_recovery": MIN_POSITION_CONTROL_RECOVERY,
        "min_established_identities": MIN_ESTABLISHED_IDENTITIES,
        "min_evaluable_dr3_baseline": MIN_EVALUABLE_DR3_BASELINE,
    }


# =================================================================== recomputation
def recompute_gaia_dr4_overlay(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Recompute everything an overlay document derives, from its stored per-target table.

    Offline and pure. Returns the rebuilt per-target records, the summary counts, the
    sentinel table, the number of distinct targets and the canonical ``content_sha256`` of
    the document. ``overlay_mismatches`` compares the result with what the document stores.
    """
    targets = [rebuild_target_record(record) for record in doc["targets"]]
    body = {key: value for key, value in doc.items() if key != "content_sha256"}
    summary, controls = summarize(targets), control_summary(targets)
    return {
        "targets": targets,
        "summary": summary,
        "controls": controls,
        "decision": decide(summary, controls),
        "sentinels": sentinel_audit(targets),
        "n_targets": len(targets),
        "n_distinct_targets": len({t["target_name"] for t in targets}),
        "content_sha256": canonical_sha256(body),
    }


def _diff(got: object, want: object, path: str, out: list[str], tol: float) -> None:
    if len(out) >= 20:
        return
    if isinstance(want, Mapping) and isinstance(got, Mapping):
        if set(got) != set(want):
            out.append(f"{path}: keys {sorted(set(got) ^ set(want))} differ")
            return
        for key in want:
            _diff(got[key], want[key], f"{path}.{key}", out, tol)
    elif isinstance(want, list | tuple) and isinstance(got, list | tuple):
        if len(got) != len(want):
            out.append(f"{path}: {len(got)} recomputed element(s), {len(want)} stored")
            return
        for index, (g, w) in enumerate(zip(got, want, strict=True)):
            _diff(g, w, f"{path}[{index}]", out, tol)
    elif (
        isinstance(want, float | int)
        and isinstance(got, float | int)
        and not isinstance(want, bool)
        and not isinstance(got, bool)
    ):
        if not math.isclose(got, want, rel_tol=tol, abs_tol=tol):
            out.append(f"{path}: recomputed {got!r}, stored {want!r}")
    elif got != want or type(got) is not type(want):
        out.append(f"{path}: recomputed {got!r}, stored {want!r}")


def overlay_mismatches(
    doc: Mapping[str, Any],
    recomputed: Mapping[str, Any] | None = None,
    *,
    tol: float = RECOMPUTE_TOLERANCE,
) -> list[str]:
    """Where a document disagrees with its own recomputation (empty when it does not).

    Compares every per-target record, the summary, the sentinel table, ``n_targets`` and
    ``content_sha256``. At most 20 differences are listed.
    """
    got = recomputed if recomputed is not None else recompute_gaia_dr4_overlay(doc)
    out: list[str] = []
    for index, (g, w) in enumerate(zip(got["targets"], doc["targets"], strict=True)):
        _diff(g, w, f"targets[{index}]({w.get('target_name')})", out, tol)
    _diff(got["summary"], doc.get("summary"), "summary", out, tol)
    _diff(got["controls"], doc.get("controls"), "controls", out, tol)
    _diff(got["decision"], doc.get("decision"), "decision", out, tol)
    _diff(got["sentinels"], doc.get("sentinels"), "sentinels", out, tol)
    if doc.get("n_targets") != got["n_targets"]:
        out.append(f"n_targets: recomputed {got['n_targets']}, stored {doc.get('n_targets')!r}")
    if doc.get("content_sha256") != got["content_sha256"]:
        out.append("content_sha256: the document does not hash to its own seal")
    return out
