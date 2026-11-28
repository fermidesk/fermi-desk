"""drand quicknet offline verifier and time witness (docs/V0_3_SPEC.md Section 5.1).

Everything here is offline and pure: no network, no clock, no file access. A pulse is
checked against constants pinned in this file, never against values fetched at run time.

Scheme ``bls-unchained-g1-rfc9380`` (quicknet): signatures live in G1 (48 bytes
compressed), the group public key in G2 (96 bytes compressed), and the signed message is
``SHA-256(u64be(round))`` with no chaining to the previous signature. A pulse verifies
when ``e(S, G2_generator) == e(H(m), K)``, and its randomness is ``SHA-256(signature)``.

Any parse error or cryptographic failure raises ``WitnessVerificationError``. The backend
is ``pyblst`` only; a rejected signature is never retried with another library.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fermi_desk.errors import WitnessVerificationError

G1_COMPRESSED_BYTES = 48
G2_COMPRESSED_BYTES = 96
RANDOMNESS_BYTES = 32
MAX_ROUND_EXCLUSIVE = 2**64
MIN_WITNESS_DELAY_SECONDS = 1800  # the witness round is at least 30 minutes after the push

# Compressed encodings of the identity ("point at infinity"): flag byte 0xc0, then zeros.
_G1_IDENTITY = bytes([0xC0]) + bytes(G1_COMPRESSED_BYTES - 1)
_G2_IDENTITY = bytes([0xC0]) + bytes(G2_COMPRESSED_BYTES - 1)

# Standard BLS12-381 G2 generator, compressed. pyblst has no generator accessor (its
# no-argument constructors build the identity), so the encoding is pinned here. It is
# cross-checked against py-ecc's generator and by the two historical quicknet pulses in
# tests/test_v03_drand.py.
BLS12_381_G2_GENERATOR_HEX = (
    "93e02b6052719f607dacd3a088274f65596bd0d09920b61ab5da61bbdc7f5049"
    "334cf11213945d57e5ac7d055d042b7e024aa2b2f08f0a91260805272dc51051"
    "c6e47ad4fa403b02b4510b647ae3d1770bac0326a805bbefd48056c8c121bdb8"
)

_LOWER_HEX_RE = re.compile(r"[0-9a-f]*")
_RFC3339_UTC_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,9}))?Z"
)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_NS = 1_000_000_000


@dataclass(frozen=True)
class DrandProfile:
    """Pinned parameters of one drand chain."""

    beacon_id: str
    chain_hash: str
    public_key: str  # compressed G2, lowercase hex
    genesis_time: int  # Unix seconds; the time of round 1
    period: int  # seconds between rounds
    scheme_id: str  # NOT covered by chain_hash; always checked separately
    dst: bytes  # hash-to-curve domain separation tag
    genesis_seed: str
    standard_g2_generator: str  # compressed G2, lowercase hex


QUICKNET_PROFILE = DrandProfile(
    beacon_id="quicknet",
    chain_hash="52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971",
    public_key=(
        "83cf0f2896adee7eb8b5f01fcad3912212c437e0073e911fb90022d3e760183c"
        "8c4b450b6a0a6c3ac6a5776a2d1064510d1fec758c921cc22b0e17e63aaf4bcb"
        "5ed66304de9cf809bd274ca73bab4af5a6e9c76a4bc09e76eae8991ef5ece45a"
    ),
    genesis_time=1692803367,  # round 1 = 2023-08-23T15:09:27Z
    period=3,
    scheme_id="bls-unchained-g1-rfc9380",
    dst=b"BLS_SIG_BLS12381G1_XMD:SHA-256_SSWU_RO_NUL_",
    genesis_seed="f477d5c89f21a17c863a7f937c6a6d15859414d2be09cd448d4279af331c5d3e",
    standard_g2_generator=BLS12_381_G2_GENERATOR_HEX,
)
QUICKNET_CHAIN_HASH_BYTES = bytes.fromhex(QUICKNET_PROFILE.chain_hash)


@dataclass(frozen=True)
class DrandPulse:
    """One beacon pulse as stored in a fixture or receipt (lowercase hex strings)."""

    round: int
    signature: str
    randomness: str | None = None


# ------------------------------------------------------------------ strict parsing
def strict_hex(text: object, n_bytes: int, name: str) -> bytes:
    """Decode exactly ``n_bytes`` of lowercase hex; anything else is rejected."""
    if type(text) is not str:
        raise WitnessVerificationError(f"{name} must be a hex string, got {type(text).__name__}")
    if len(text) != 2 * n_bytes or _LOWER_HEX_RE.fullmatch(text) is None:
        raise WitnessVerificationError(
            f"{name} must be exactly {2 * n_bytes} lowercase hex characters"
        )
    return bytes.fromhex(text)


def _exact_int(value: object, name: str) -> int:
    if type(value) is not int:  # rejects bool, float, str and int subclasses
        raise WitnessVerificationError(f"{name} must be an int, got {type(value).__name__}")
    return value


def recompute_chain_hash(profile: DrandProfile) -> str:
    """drand chain fingerprint: SHA-256(u32be(period) || i64be(genesis) || key || seed || id).

    ``scheme_id`` is not an input, which is why it is verified separately everywhere.
    """
    period = _exact_int(profile.period, "period")
    genesis = _exact_int(profile.genesis_time, "genesis_time")
    if not 0 < period < 2**32 or not -(2**63) <= genesis < 2**63:
        raise WitnessVerificationError("drand profile period / genesis_time out of range")
    digest = hashlib.sha256()
    digest.update(period.to_bytes(4, "big"))
    digest.update(genesis.to_bytes(8, "big", signed=True))
    digest.update(strict_hex(profile.public_key, G2_COMPRESSED_BYTES, "public_key"))
    digest.update(strict_hex(profile.genesis_seed, 32, "genesis_seed"))
    digest.update(profile.beacon_id.encode("ascii"))
    return digest.hexdigest()


def check_quicknet_profile() -> None:
    """Self-check of the pinned constants; raises if this file was edited inconsistently."""
    profile = QUICKNET_PROFILE
    if not hmac.compare_digest(recompute_chain_hash(profile), profile.chain_hash):
        raise WitnessVerificationError("pinned quicknet chain_hash does not match its inputs")
    if profile.standard_g2_generator != BLS12_381_G2_GENERATOR_HEX:
        raise WitnessVerificationError("pinned G2 generator mismatch")
    strict_hex(profile.standard_g2_generator, G2_COMPRESSED_BYTES, "standard_g2_generator")
    try:
        profile.dst.decode("ascii")
    except UnicodeDecodeError as exc:
        raise WitnessVerificationError("pinned DST must be ASCII") from exc
    if b"\x00" in profile.dst or not profile.dst.endswith(b"_"):
        raise WitnessVerificationError("pinned DST must end with '_' and contain no NUL")


# -------------------------------------------------------------------- BLS12-381
def _decode_point(raw: object, n_bytes: int, identity: bytes, element: type, name: str):
    if type(raw) is not bytes or len(raw) != n_bytes:
        raise WitnessVerificationError(f"{name} must be exactly {n_bytes} bytes")
    if raw == identity:
        raise WitnessVerificationError(f"{name} is the identity point")
    try:
        # blst checks the encoding, curve membership and the prime-order subgroup here.
        # The point is used as decoded: an untrusted point is never cofactor-cleared.
        point = element.uncompress(raw)
        again = point.compress()
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:  # a Rust panic surfaces as a BaseException subclass
        raise WitnessVerificationError(f"{name} failed to decode: {exc}") from exc
    if type(again) is not bytes or again == identity:
        raise WitnessVerificationError(f"{name} is the identity point")
    if not hmac.compare_digest(again, raw):
        raise WitnessVerificationError(f"{name} is not in canonical compressed form")
    return point


def verify_bls_g1_signature(
    *, signature: bytes, message: bytes, public_key: bytes, dst: bytes
) -> None:
    """Verify a G1 signature under a G2 public key: ``e(S, G2) == e(H(message), K)``.

    Rejects the identity for both the signature and the key (the pairing equation holds
    trivially for an identity signature under an identity key), non-canonical encodings,
    and points outside the prime-order subgroup. Raises ``WitnessVerificationError``.
    """
    if type(message) is not bytes or type(dst) is not bytes or not dst:
        raise WitnessVerificationError("message and dst must be bytes (dst non-empty)")
    try:
        import pyblst
    except ImportError as exc:  # fail closed: there is no fallback verifier
        raise WitnessVerificationError(f"pyblst backend unavailable: {exc}") from exc
    sig_point = _decode_point(
        signature, G1_COMPRESSED_BYTES, _G1_IDENTITY, pyblst.BlstP1Element, "signature"
    )
    key_point = _decode_point(
        public_key, G2_COMPRESSED_BYTES, _G2_IDENTITY, pyblst.BlstP2Element, "public key"
    )
    generator = _decode_point(
        bytes.fromhex(BLS12_381_G2_GENERATOR_HEX),
        G2_COMPRESSED_BYTES,
        _G2_IDENTITY,
        pyblst.BlstP2Element,
        "G2 generator",
    )
    try:
        hashed = pyblst.BlstP1Element.hash_to_group(message, dst)
        ok = pyblst.final_verify(
            pyblst.miller_loop(sig_point, generator), pyblst.miller_loop(hashed, key_point)
        )
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:
        raise WitnessVerificationError(f"pairing check failed to run: {exc}") from exc
    if ok is not True:
        raise WitnessVerificationError("BLS signature does not verify")


def round_message(round_number: int) -> bytes:
    """The message quicknet signs for a round: ``SHA-256(u64be(round))``."""
    value = _exact_int(round_number, "round")
    if not 1 <= value < MAX_ROUND_EXCLUSIVE:
        raise WitnessVerificationError("round must satisfy 1 <= round < 2**64")
    return hashlib.sha256(value.to_bytes(8, "big")).digest()


def verify_quicknet_pulse(
    pulse: DrandPulse,
    expected_round: int,
    *,
    chain_hash: str = QUICKNET_PROFILE.chain_hash,
    scheme_id: str = QUICKNET_PROFILE.scheme_id,
    require_randomness: bool = False,
) -> bytes:
    """Verify a quicknet pulse for ``expected_round`` and return its 32 randomness bytes.

    ``chain_hash`` and ``scheme_id`` are the values *declared* alongside the pulse; each
    must equal the pinned quicknet constant. They are separate checks because drand's
    chain hash does not cover the scheme. Stored fixtures and receipts pass
    ``require_randomness=True``.
    """
    check_quicknet_profile()
    profile = QUICKNET_PROFILE
    declared_chain = strict_hex(chain_hash, 32, "chain_hash")
    if not hmac.compare_digest(declared_chain, QUICKNET_CHAIN_HASH_BYTES):
        raise WitnessVerificationError("chain_hash is not the pinned quicknet chain")
    if type(scheme_id) is not str or scheme_id != profile.scheme_id:
        raise WitnessVerificationError(
            f"scheme_id must be {profile.scheme_id!r} (the chain hash does not cover it)"
        )
    if not isinstance(pulse, DrandPulse):
        raise WitnessVerificationError("pulse must be a DrandPulse")
    expected = _exact_int(expected_round, "expected_round")
    if not 1 <= expected < MAX_ROUND_EXCLUSIVE:
        raise WitnessVerificationError("expected_round must satisfy 1 <= round < 2**64")
    if _exact_int(pulse.round, "pulse.round") != expected:
        raise WitnessVerificationError(
            f"pulse.round {pulse.round} is not the expected round {expected}"
        )
    signature = strict_hex(pulse.signature, G1_COMPRESSED_BYTES, "signature")
    if pulse.randomness is None:
        if require_randomness:
            raise WitnessVerificationError("randomness is required on a stored pulse")
        declared_randomness = None
    else:
        declared_randomness = strict_hex(pulse.randomness, RANDOMNESS_BYTES, "randomness")
    verify_bls_g1_signature(
        signature=signature,
        message=round_message(expected),
        public_key=bytes.fromhex(profile.public_key),
        dst=profile.dst,
    )
    randomness = hashlib.sha256(signature).digest()
    if declared_randomness is not None and not hmac.compare_digest(randomness, declared_randomness):
        raise WitnessVerificationError("randomness is not SHA-256(signature)")
    return randomness


# ------------------------------------------------------------------ time witness
def parse_utc_timestamp_ns(text: object) -> int:
    """Exact integer nanoseconds since the Unix epoch for ``YYYY-MM-DDTHH:MM:SS[.f]Z``.

    Only the UTC ``Z`` form with up to nine fractional digits is accepted; the conversion
    never passes through a float.
    """
    if type(text) is not str:
        raise WitnessVerificationError("timestamp must be an RFC 3339 UTC string")
    match = _RFC3339_UTC_RE.fullmatch(text)
    if match is None:
        raise WitnessVerificationError(
            f"timestamp {text!r} is not of the form YYYY-MM-DDTHH:MM:SS[.fffffffff]Z"
        )
    year, month, day, hour, minute, second = (int(match.group(i)) for i in range(1, 7))
    try:
        moment = datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    except ValueError as exc:
        raise WitnessVerificationError(f"timestamp {text!r} is not a valid instant") from exc
    seconds = (moment - _EPOCH) // timedelta(seconds=1)
    fraction = (match.group(7) or "").ljust(9, "0")
    return seconds * _NS + int(fraction)


def round_time_unix_s(round_number: int) -> int:
    """Scheduled Unix time (seconds) of a quicknet round: ``genesis + period * (r - 1)``."""
    value = _exact_int(round_number, "round")
    if not 1 <= value < MAX_ROUND_EXCLUSIVE:
        raise WitnessVerificationError("round must satisfy 1 <= round < 2**64")
    return QUICKNET_PROFILE.genesis_time + QUICKNET_PROFILE.period * (value - 1)


def first_round_at_or_after_ns(target_ns: int) -> int:
    """The first quicknet round scheduled at or after ``target_ns`` (integer nanoseconds).

    Integer ceiling division: for whole seconds this is ``1 + max(0, (target - genesis +
    2) // 3)``; any fraction of a second past a round boundary advances to the next round.
    """
    target = _exact_int(target_ns, "target_ns")
    genesis_ns = QUICKNET_PROFILE.genesis_time * _NS
    period_ns = QUICKNET_PROFILE.period * _NS
    steps = max(0, -((genesis_ns - target) // period_ns))  # ceil((target - genesis) / period)
    round_number = 1 + steps
    if round_number >= MAX_ROUND_EXCLUSIVE:
        raise WitnessVerificationError("target time is beyond the last representable round")
    if round_time_unix_s(round_number) * _NS < target or (
        round_number > 1 and round_time_unix_s(round_number - 1) * _NS >= target
    ):
        raise WitnessVerificationError("witness round arithmetic self-check failed")
    return round_number


def select_witness_round(
    server_created_at_utc: str | int,
    *,
    min_delay_seconds: int = MIN_WITNESS_DELAY_SECONDS,
) -> int:
    """The witness round for an upstream push: first round >= created_at + min_delay.

    ``server_created_at_utc`` is the authoritative GitHub server timestamp of the trusted
    upstream push run: an RFC 3339 UTC string (sub-second digits honoured exactly) or an
    exact integer of Unix seconds. This is the only time input. A contributor-declared
    ``frozen_at_utc`` is not a parameter and can never move the round. Floats are refused.
    """
    delay = _exact_int(min_delay_seconds, "min_delay_seconds")
    if delay < MIN_WITNESS_DELAY_SECONDS:
        raise WitnessVerificationError(
            f"min_delay_seconds must be at least {MIN_WITNESS_DELAY_SECONDS}"
        )
    if type(server_created_at_utc) is int:
        created_ns = server_created_at_utc * _NS
    elif type(server_created_at_utc) is str:
        created_ns = parse_utc_timestamp_ns(server_created_at_utc)
    else:
        raise WitnessVerificationError(
            "server_created_at_utc must be an RFC 3339 UTC string or integer Unix seconds"
        )
    return first_round_at_or_after_ns(created_ns + delay * _NS)
