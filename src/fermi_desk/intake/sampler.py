"""Length-prefixed seed derivation and the deterministic cone sampler (V0_3_SPEC Sec. 5.1).

Everything is specified at the byte level and uses SHA-256 only (no NumPy generator, no
``random`` module), so an implementation in any language reproduces a draw byte for byte.

Wire formats (``u32be`` / ``u64be`` are unsigned big-endian integers)::

    frame(f1, ..., fn) = u32be(len(f1)) || f1 || ... || u32be(len(fn)) || fn

    seed = SHA-256(frame(protocol_version, job_id, assignment_id,   # ASCII bytes
                         freeze_sha256, chain_hash,                 # 32 raw bytes each
                         u64be(round),                              # 8 bytes
                         verified_randomness))                      # 32 raw bytes

    pool_sha256 = SHA-256(frame(POOL_DOMAIN_TAG) || u32be(n)
                          || frame(cone_id, ra_deg, dec_deg, radius_deg)  # per cone, sorted
                          || ...)

    word stream: block(c) = SHA-256(seed || u32be(c)) for c = 0, 1, 2, ...; each block
    yields four u64be words, in order.

    uniform index below m: take words until one is < floor(2**64 / m) * m; return it mod m.

    draw of k from the n sorted cones (partial Fisher-Yates): for i = 0 .. k-1, pick
    j = i + (uniform index below n - i), swap positions i and j, emit position i.

Coordinates are canonical decimal strings in degrees (ICRS unless the mission spec says
otherwise), so that one sky position has exactly one byte representation.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from fermi_desk.errors import WitnessVerificationError

PROTOCOL_VERSION = "fermi-desk/v0.3/p0"
POOL_DOMAIN_TAG = b"fermi-desk/v0.3/p0/cone-pool"
MAX_POOL_CONES = 16_384

_ASCII_TOKEN_RE = re.compile(r"[\x21-\x7e]{1,128}")
_CONE_ID_RE = re.compile(r"[a-z0-9][a-z0-9_]{0,63}")
# Canonical decimal: no sign except '-', no leading zeros, no exponent, no trailing zeros
# after the point, at most 12 fractional digits.
_CANONICAL_DECIMAL_RE = re.compile(r"-?(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{0,11}[1-9])?")
_U64 = 2**64


def frame_fields(fields: Sequence[bytes]) -> bytes:
    """Concatenate ``u32be(len(field)) || field`` over ``fields``."""
    out = bytearray()
    for field in fields:
        if type(field) is not bytes:
            raise WitnessVerificationError("framed fields must be bytes")
        if len(field) >= 2**32:
            raise WitnessVerificationError("framed field too long")
        out += len(field).to_bytes(4, "big")
        out += field
    return bytes(out)


def _ascii_token(value: object, name: str) -> bytes:
    if type(value) is not str or _ASCII_TOKEN_RE.fullmatch(value) is None:
        raise WitnessVerificationError(
            f"{name} must be 1-128 printable ASCII characters without whitespace"
        )
    return value.encode("ascii")


def _raw32(value: object, name: str) -> bytes:
    if type(value) is not bytes or len(value) != 32:
        raise WitnessVerificationError(f"{name} must be exactly 32 raw bytes")
    return value


def derive_assignment_seed(
    protocol_version: str,
    job_id: str,
    assignment_id: str,
    freeze_sha256: bytes,
    chain_hash: bytes,
    round: int,
    verified_randomness: bytes,
) -> bytes:
    """SHA-256 over the seven length-prefixed fields, in this exact order."""
    if type(round) is not int or not 1 <= round < _U64:
        raise WitnessVerificationError("round must be an int with 1 <= round < 2**64")
    preimage = frame_fields(
        [
            _ascii_token(protocol_version, "protocol_version"),
            _ascii_token(job_id, "job_id"),
            _ascii_token(assignment_id, "assignment_id"),
            _raw32(freeze_sha256, "freeze_sha256"),
            _raw32(chain_hash, "chain_hash"),
            round.to_bytes(8, "big"),
            _raw32(verified_randomness, "verified_randomness"),
        ]
    )
    return hashlib.sha256(preimage).digest()


# ------------------------------------------------------------------- cone pool
def canonical_decimal(text: object, name: str) -> Decimal:
    """Parse a canonical decimal string exactly; reject every other spelling."""
    if type(text) is not str or _CANONICAL_DECIMAL_RE.fullmatch(text) is None or text == "-0":
        raise WitnessVerificationError(
            f"{name} must be a canonical decimal string (no exponent, no leading or trailing "
            f"zeros, at most 12 fractional digits), got {text!r}"
        )
    return Decimal(text)


@dataclass(frozen=True)
class ConeCandidate:
    """One eligible sky cone. Angles are canonical decimal strings in degrees."""

    cone_id: str
    ra_deg: str
    dec_deg: str
    radius_deg: str


def _check_cone(cone: object) -> ConeCandidate:
    if not isinstance(cone, ConeCandidate):
        raise WitnessVerificationError("pool entries must be ConeCandidate instances")
    if type(cone.cone_id) is not str or _CONE_ID_RE.fullmatch(cone.cone_id) is None:
        raise WitnessVerificationError(f"cone_id {cone.cone_id!r} is not a lowercase ASCII slug")
    ra = canonical_decimal(cone.ra_deg, f"{cone.cone_id}.ra_deg")
    dec = canonical_decimal(cone.dec_deg, f"{cone.cone_id}.dec_deg")
    radius = canonical_decimal(cone.radius_deg, f"{cone.cone_id}.radius_deg")
    if not 0 <= ra < 360:
        raise WitnessVerificationError(f"{cone.cone_id}: ra_deg must satisfy 0 <= ra < 360")
    if not -90 <= dec <= 90:
        raise WitnessVerificationError(f"{cone.cone_id}: dec_deg must satisfy -90 <= dec <= 90")
    if not 0 < radius <= 180:
        raise WitnessVerificationError(f"{cone.cone_id}: radius_deg must satisfy 0 < r <= 180")
    return cone


def canonical_pool(pool: Sequence[ConeCandidate]) -> tuple[ConeCandidate, ...]:
    """Validate a candidate pool and return it in canonical order.

    Cone ids must be unique, so the order (by ASCII bytes of ``cone_id``, then the
    coordinate strings) does not depend on the order the pool was supplied in.
    """
    cones = [_check_cone(cone) for cone in pool]
    if not cones:
        raise WitnessVerificationError("the candidate cone pool is empty")
    if len(cones) > MAX_POOL_CONES:
        raise WitnessVerificationError(f"the candidate pool exceeds {MAX_POOL_CONES} cones")
    ids = [cone.cone_id for cone in cones]
    if len(set(ids)) != len(ids):
        duplicate = sorted({i for i in ids if ids.count(i) > 1})[0]
        raise WitnessVerificationError(f"duplicate cone_id {duplicate!r} in the candidate pool")
    return tuple(
        sorted(
            cones,
            key=lambda c: (
                c.cone_id.encode("ascii"),
                c.ra_deg.encode("ascii"),
                c.dec_deg.encode("ascii"),
                c.radius_deg.encode("ascii"),
            ),
        )
    )


def pool_digest(pool: Sequence[ConeCandidate]) -> bytes:
    """SHA-256 of the canonical pool (see the module docstring for the framing)."""
    cones = canonical_pool(pool)
    digest = hashlib.sha256()
    digest.update(frame_fields([POOL_DOMAIN_TAG]))
    digest.update(len(cones).to_bytes(4, "big"))
    for cone in cones:
        digest.update(
            frame_fields(
                [
                    cone.cone_id.encode("ascii"),
                    cone.ra_deg.encode("ascii"),
                    cone.dec_deg.encode("ascii"),
                    cone.radius_deg.encode("ascii"),
                ]
            )
        )
    return digest.digest()


# ------------------------------------------------------------- uniform index stream
def sha256_word_stream(seed: bytes) -> Callable[[], int]:
    """Return ``next_word()`` yielding the u64be words of ``SHA-256(seed || u32be(c))``."""
    key = _raw32(seed, "seed")
    state = {"counter": 0, "words": []}

    def next_word() -> int:
        if not state["words"]:
            counter = state["counter"]
            if counter >= 2**32:
                raise WitnessVerificationError("index stream counter exhausted")
            block = hashlib.sha256(key + counter.to_bytes(4, "big")).digest()
            state["words"] = [int.from_bytes(block[i : i + 8], "big") for i in range(0, 32, 8)]
            state["counter"] = counter + 1
        return state["words"].pop(0)

    return next_word


def uniform_index_below(m: int, next_word: Callable[[], int]) -> int:
    """An unbiased index in ``[0, m)``: reject words at or above ``floor(2**64 / m) * m``."""
    if type(m) is not int or not 1 <= m < _U64:
        raise WitnessVerificationError("uniform_index_below needs an int 1 <= m < 2**64")
    limit = (_U64 // m) * m
    while True:
        word = next_word()
        if type(word) is not int or not 0 <= word < _U64:
            raise WitnessVerificationError("index stream produced an invalid word")
        if word < limit:
            return word % m


@dataclass(frozen=True)
class ConeDraw:
    """A verified draw: the canonical pool digest and the cone ids in draw order."""

    pool_sha256: str
    n_pool: int
    cone_ids: tuple[str, ...]


def sample_cones_from_seed(seed: bytes, pool: Sequence[ConeCandidate], n_cones: int) -> ConeDraw:
    """Draw ``n_cones`` distinct cones from ``pool`` without replacement, keyed by ``seed``."""
    cones = list(canonical_pool(pool))
    if type(n_cones) is not int or not 1 <= n_cones <= len(cones):
        raise WitnessVerificationError(
            f"n_cones must be an int with 1 <= n_cones <= pool size ({len(cones)})"
        )
    next_word = sha256_word_stream(seed)
    drawn: list[str] = []
    for i in range(n_cones):
        j = i + uniform_index_below(len(cones) - i, next_word)
        cones[i], cones[j] = cones[j], cones[i]
        drawn.append(cones[i].cone_id)
    return ConeDraw(pool_sha256=pool_digest(pool).hex(), n_pool=len(cones), cone_ids=tuple(drawn))
