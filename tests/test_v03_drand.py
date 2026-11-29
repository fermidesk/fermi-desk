"""v0.3.0a (P0-A): drand quicknet verifier, time witness, seed framing and cone sampler.

100% offline. The two positive vectors are real historical quicknet pulses (rounds 1 and
42). Every cryptographic claim is checked in two independent backends:

- ``pyblst`` (the production verifier in ``fermi_desk.intake.drand``), and
- ``py-ecc`` (a pure-Python reference written out below, with explicit non-identity and
  subgroup checks). py-ecc is a dev-only dependency and is never a fallback.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from conftest import ROOT
from fermi_desk.errors import IntakeError, WitnessVerificationError
from fermi_desk.intake import drand, sampler
from fermi_desk.intake.artifact_validator import validate_envelope
from fermi_desk.intake.drand import (
    BLS12_381_G2_GENERATOR_HEX,
    QUICKNET_CHAIN_HASH_BYTES,
    QUICKNET_PROFILE,
    DrandPulse,
    first_round_at_or_after_ns,
    parse_utc_timestamp_ns,
    recompute_chain_hash,
    round_message,
    round_time_unix_s,
    select_witness_round,
    verify_bls_g1_signature,
    verify_quicknet_pulse,
)
from fermi_desk.intake.sampler import (
    ConeCandidate,
    derive_assignment_seed,
    frame_fields,
    pool_digest,
    sample_cones_from_seed,
    sha256_word_stream,
    uniform_index_below,
)
from fermi_desk.intake.schemas import Phase0MissionSpec, WitnessedAssignment
from fermi_desk.intake.witness import verify_witnessed_assignment
from v03_helpers import (
    CREATED_AT_FOR_ROUND_42,
    GENESIS,
    PULSE_1,
    PULSE_42,
    ROUND_1_MESSAGE,
    ROUND_1_RANDOMNESS,
    ROUND_1_SIGNATURE,
    ROUND_42_MESSAGE,
    ROUND_42_RANDOMNESS,
    ROUND_42_SIGNATURE,
    Bundle,
    cone_pool,
)

PINNED_DST = b"BLS_SIG_BLS12381G1_XMD:SHA-256_SSWU_RO_NUL_"
WRONG_DST = b"BLS_SIG_BLS12381G2_XMD:SHA-256_SSWU_RO_NUL_"
PINNED_SCHEME = "bls-unchained-g1-rfc9380"
WRONG_SCHEME = "bls-unchained-on-g1"
G1_INFINITY = "c0" + "00" * 47
G2_INFINITY = "c0" + "00" * 95
G1_X4_OUTSIDE_SUBGROUP = "80" + "00" * 46 + "04"
GOLDEN_SEED = "d57eabdbc713c9bd819df562b0ac067869c90d344255e850073415989a324fe6"
GOLDEN_POOL_SHA256 = "b31e8643107e39b0eb2708e21db225a1689c48d0a4a84da702c18c4d72b92b3a"
GOLDEN_DRAW = ("cone_09", "cone_02", "cone_10", "cone_08", "cone_11", "cone_00")
NS = 10**9


# ------------------------------------------------- independent py-ecc reference verifier
def ecc_verify_signature(signature: bytes, message: bytes, public_key: bytes, dst: bytes) -> bool:
    """Reference ``e(S, G2) == e(H(m), K)`` in py-ecc, written independently of pyblst."""
    from py_ecc.bls.hash_to_curve import hash_to_G1
    from py_ecc.bls.point_compression import decompress_G1, decompress_G2
    from py_ecc.optimized_bls12_381 import G2, curve_order, is_inf, multiply, pairing

    if len(signature) != 48 or len(public_key) != 96:
        return False
    try:
        sig_point = decompress_G1(int.from_bytes(signature, "big"))
        key_point = decompress_G2(
            (int.from_bytes(public_key[:48], "big"), int.from_bytes(public_key[48:], "big"))
        )
    except ValueError:
        return False
    if is_inf(sig_point) or is_inf(key_point):  # explicit non-identity check
        return False
    if not is_inf(multiply(sig_point, curve_order)):  # explicit G1 subgroup check
        return False
    if not is_inf(multiply(key_point, curve_order)):  # explicit G2 subgroup check
        return False
    hashed = hash_to_G1(message, dst, hashlib.sha256)
    return pairing(G2, sig_point) == pairing(key_point, hashed)


@dataclasses.dataclass(frozen=True)
class Case:
    """One pulse-verification scenario, run through both backends."""

    round: int = 42
    signature: str = ROUND_42_SIGNATURE
    randomness: str = ROUND_42_RANDOMNESS
    expected_round: int = 42
    scheme_id: str = PINNED_SCHEME
    dst: bytes = PINNED_DST
    public_key: str = QUICKNET_PROFILE.public_key


def blst_accepts(case: Case) -> bool:
    """Production path. Non-pinned keys / DSTs can only be exercised through the primitive."""
    try:
        if case.dst == PINNED_DST and case.public_key == QUICKNET_PROFILE.public_key:
            verify_quicknet_pulse(
                DrandPulse(case.round, case.signature, case.randomness),
                case.expected_round,
                scheme_id=case.scheme_id,
                require_randomness=True,
            )
        else:
            verify_bls_g1_signature(
                signature=bytes.fromhex(case.signature),
                message=round_message(case.expected_round),
                public_key=bytes.fromhex(case.public_key),
                dst=case.dst,
            )
    except WitnessVerificationError:
        return False
    return True


def ecc_accepts(case: Case) -> bool:
    """The same pulse rules re-implemented around the py-ecc reference verifier."""
    if case.scheme_id != PINNED_SCHEME:
        return False
    if type(case.round) is not int or case.round != case.expected_round:
        return False
    signature = bytes.fromhex(case.signature)
    message = hashlib.sha256(case.expected_round.to_bytes(8, "big")).digest()
    if not ecc_verify_signature(signature, message, bytes.fromhex(case.public_key), case.dst):
        return False
    return hashlib.sha256(signature).hexdigest() == case.randomness


BACKENDS = pytest.mark.parametrize("accepts", [blst_accepts, ecc_accepts], ids=["pyblst", "py-ecc"])

NEGATIVE_CASES = {
    "wrong_dst": Case(dst=WRONG_DST),
    "relabeled_round_42_as_43": Case(round=43, expected_round=43),
    "expected_round_differs_from_pulse_round": Case(round=42, expected_round=43),
    "mismatched_randomness": Case(randomness="00" * 32),
    "g1_infinity_signature": Case(
        signature=G1_INFINITY, randomness=hashlib.sha256(bytes.fromhex(G1_INFINITY)).hexdigest()
    ),
    "g2_identity_public_key": Case(public_key=G2_INFINITY),
    "g1_infinity_signature_under_g2_identity_key": Case(
        signature=G1_INFINITY, public_key=G2_INFINITY
    ),
    "x4_on_curve_outside_subgroup": Case(
        signature=G1_X4_OUTSIDE_SUBGROUP,
        randomness=hashlib.sha256(bytes.fromhex(G1_X4_OUTSIDE_SUBGROUP)).hexdigest(),
    ),
    "wrong_scheme_id_with_matching_chain_hash": Case(scheme_id=WRONG_SCHEME),
    "round_1_signature_presented_as_round_42": Case(
        signature=ROUND_1_SIGNATURE, randomness=ROUND_1_RANDOMNESS
    ),
}


# ------------------------------------------------------------------ pinned constants
def test_quicknet_profile_constants_and_chain_hash_self_check():
    p = QUICKNET_PROFILE
    assert p.beacon_id == "quicknet"
    assert p.chain_hash == "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
    assert p.genesis_time == 1692803367 and p.period == 3
    assert p.scheme_id == PINNED_SCHEME
    assert p.dst == PINNED_DST and p.dst.endswith(b"_") and b"\x00" not in p.dst
    assert len(bytes.fromhex(p.public_key)) == 96
    assert len(bytes.fromhex(p.standard_g2_generator)) == 96
    # SHA256(u32be(period) || i64be(genesis) || public_key || genesis_seed || b"quicknet")
    by_hand = hashlib.sha256(
        (3).to_bytes(4, "big")
        + (1692803367).to_bytes(8, "big", signed=True)
        + bytes.fromhex(p.public_key)
        + bytes.fromhex(p.genesis_seed)
        + b"quicknet"
    ).hexdigest()
    assert by_hand == p.chain_hash == recompute_chain_hash(p)
    assert bytes.fromhex(p.chain_hash) == QUICKNET_CHAIN_HASH_BYTES
    drand.check_quicknet_profile()
    assert round_time_unix_s(1) == GENESIS  # round 1 = 2023-08-23T15:09:27Z
    assert parse_utc_timestamp_ns("2023-08-23T15:09:27Z") == GENESIS * NS


def test_chain_hash_does_not_cover_scheme_id_or_dst():
    """Why scheme_id is verified separately: changing it leaves the chain hash intact."""
    relabeled = dataclasses.replace(QUICKNET_PROFILE, scheme_id=WRONG_SCHEME, dst=WRONG_DST)
    assert recompute_chain_hash(relabeled) == QUICKNET_PROFILE.chain_hash
    for change in ({"period": 30}, {"genesis_time": GENESIS + 1}, {"beacon_id": "default"}):
        assert recompute_chain_hash(dataclasses.replace(QUICKNET_PROFILE, **change)) != (
            QUICKNET_PROFILE.chain_hash
        )


def test_self_check_fails_closed_on_an_inconsistent_pinned_profile(monkeypatch):
    broken = dataclasses.replace(QUICKNET_PROFILE, period=30)
    monkeypatch.setattr(drand, "QUICKNET_PROFILE", broken)
    with pytest.raises(WitnessVerificationError, match="chain_hash"):
        verify_quicknet_pulse(PULSE_42, 42)


def test_pinned_g2_generator_matches_the_py_ecc_generator_and_pyblst_default_is_identity():
    import pyblst
    from py_ecc.bls.point_compression import compress_G2
    from py_ecc.optimized_bls12_381 import G2

    z1, z2 = compress_G2(G2)
    assert (z1.to_bytes(48, "big") + z2.to_bytes(48, "big")).hex() == BLS12_381_G2_GENERATOR_HEX
    assert QUICKNET_PROFILE.standard_g2_generator == BLS12_381_G2_GENERATOR_HEX
    # The reason the generator is pinned: pyblst's constructor yields the identity.
    assert pyblst.BlstP2Element().compress().hex() == G2_INFINITY
    assert pyblst.BlstP1Element().compress().hex() == G1_INFINITY


def test_backend_versions_are_the_pinned_ones():
    from importlib.metadata import version

    assert version("pyblst") == "0.3.15"
    assert version("py-ecc") == "8.0.0"


# ---------------------------------------------------------- golden vectors, two backends
@pytest.mark.parametrize(
    ("pulse", "message_hex"),
    [(PULSE_1, ROUND_1_MESSAGE), (PULSE_42, ROUND_42_MESSAGE)],
    ids=["round_1", "round_42"],
)
def test_historical_quicknet_pulse_verifies_in_pyblst(pulse, message_hex):
    assert round_message(pulse.round).hex() == message_hex
    assert hashlib.sha256(pulse.round.to_bytes(8, "big")).hexdigest() == message_hex
    randomness = verify_quicknet_pulse(pulse, pulse.round, require_randomness=True)
    assert randomness.hex() == pulse.randomness
    assert randomness == hashlib.sha256(bytes.fromhex(pulse.signature)).digest()
    # Randomness is optional on a live pulse and is still recomputed and returned.
    assert verify_quicknet_pulse(DrandPulse(pulse.round, pulse.signature), pulse.round) == (
        randomness
    )


@pytest.mark.parametrize("pulse", [PULSE_1, PULSE_42], ids=["round_1", "round_42"])
def test_historical_quicknet_pulse_verifies_in_py_ecc(pulse):
    case = Case(
        round=pulse.round,
        signature=pulse.signature,
        randomness=pulse.randomness,
        expected_round=pulse.round,
    )
    assert ecc_accepts(case) is True
    assert blst_accepts(case) is True


@BACKENDS
@pytest.mark.parametrize("name", sorted(NEGATIVE_CASES))
def test_negative_fixture_fails_in_both_backends(accepts, name):
    assert accepts(NEGATIVE_CASES[name]) is False
    assert accepts(Case()) is True  # the unmodified round-42 pulse still passes this backend


def test_identity_signature_under_identity_key_satisfies_the_bare_pairing_equation():
    """The attack the explicit identity checks exist for: e(0, G2) == e(H, 0) holds."""
    import pyblst

    zero_sig = pyblst.BlstP1Element.uncompress(bytes.fromhex(G1_INFINITY))
    zero_key = pyblst.BlstP2Element.uncompress(bytes.fromhex(G2_INFINITY))
    generator = pyblst.BlstP2Element.uncompress(bytes.fromhex(BLS12_381_G2_GENERATOR_HEX))
    hashed = pyblst.BlstP1Element.hash_to_group(round_message(42), PINNED_DST)
    assert pyblst.final_verify(
        pyblst.miller_loop(zero_sig, generator), pyblst.miller_loop(hashed, zero_key)
    )
    with pytest.raises(WitnessVerificationError, match="identity"):
        verify_bls_g1_signature(
            signature=bytes.fromhex(G1_INFINITY),
            message=round_message(42),
            public_key=bytes.fromhex(G2_INFINITY),
            dst=PINNED_DST,
        )


def test_subgroup_regression_fixture_is_on_curve_but_rejected_at_decode():
    import pyblst
    from py_ecc.bls.point_compression import decompress_G1
    from py_ecc.optimized_bls12_381 import b, curve_order, is_inf, is_on_curve, multiply

    raw = bytes.fromhex(G1_X4_OUTSIDE_SUBGROUP)
    point = decompress_G1(int.from_bytes(raw, "big"))  # x = 4 decodes: it is on the curve
    assert is_on_curve(point, b)
    assert not is_inf(multiply(point, curve_order))  # but not in the prime-order subgroup
    with pytest.raises(ValueError, match="NOT_IN_GROUP"):
        pyblst.BlstP1Element.uncompress(raw)
    with pytest.raises(WitnessVerificationError, match="failed to decode"):
        verify_bls_g1_signature(
            signature=raw,
            message=round_message(42),
            public_key=bytes.fromhex(QUICKNET_PROFILE.public_key),
            dst=PINNED_DST,
        )


# -------------------------------------------------------------- strict input handling
@pytest.mark.parametrize(
    "expected_round", [True, 42.0, "42", 0, -1, 2**64, None], ids=lambda v: repr(v)
)
def test_expected_round_must_be_an_exact_in_range_int(expected_round):
    with pytest.raises(WitnessVerificationError):
        verify_quicknet_pulse(PULSE_42, expected_round)


@pytest.mark.parametrize("pulse_round", [True, 42.0, "42", 43, None], ids=lambda v: repr(v))
def test_pulse_round_must_be_an_exact_int_equal_to_the_expected_round(pulse_round):
    with pytest.raises(WitnessVerificationError):
        verify_quicknet_pulse(DrandPulse(pulse_round, ROUND_42_SIGNATURE), 42)


def test_bool_round_one_is_not_accepted_as_round_one():
    """True == 1 in Python; the real round-1 pulse must not verify under a bool round."""
    with pytest.raises(WitnessVerificationError, match="must be an int"):
        verify_quicknet_pulse(DrandPulse(True, ROUND_1_SIGNATURE, ROUND_1_RANDOMNESS), 1)
    with pytest.raises(WitnessVerificationError, match="must be an int"):
        verify_quicknet_pulse(PULSE_1, True)


@pytest.mark.parametrize(
    "signature",
    [
        ROUND_42_SIGNATURE.upper(),
        ROUND_42_SIGNATURE[:-2],
        ROUND_42_SIGNATURE + "00",
        " " + ROUND_42_SIGNATURE[2:] + " ",
        "0x" + ROUND_42_SIGNATURE[2:],
        bytes.fromhex(ROUND_42_SIGNATURE),
        None,
    ],
    ids=["uppercase", "short", "long", "whitespace", "0x_prefix", "raw_bytes", "none"],
)
def test_signature_hex_must_be_exact_lowercase_48_bytes(signature):
    with pytest.raises(WitnessVerificationError):
        verify_quicknet_pulse(DrandPulse(42, signature), 42)


@pytest.mark.parametrize(
    "randomness",
    [ROUND_42_RANDOMNESS.upper(), ROUND_42_RANDOMNESS[:-2], "00" * 32, ROUND_1_RANDOMNESS],
    ids=["uppercase", "short", "zeros", "other_round"],
)
def test_supplied_randomness_must_be_exact_and_equal_sha256_of_signature(randomness):
    with pytest.raises(WitnessVerificationError):
        verify_quicknet_pulse(DrandPulse(42, ROUND_42_SIGNATURE, randomness), 42)


def test_stored_pulse_requires_randomness():
    with pytest.raises(WitnessVerificationError, match="randomness is required"):
        verify_quicknet_pulse(DrandPulse(42, ROUND_42_SIGNATURE), 42, require_randomness=True)


def test_declared_chain_hash_and_scheme_id_are_checked_separately():
    with pytest.raises(WitnessVerificationError, match="scheme_id"):
        verify_quicknet_pulse(PULSE_42, 42, scheme_id=WRONG_SCHEME)
    with pytest.raises(WitnessVerificationError, match="chain_hash"):
        verify_quicknet_pulse(PULSE_42, 42, chain_hash="00" * 32)
    with pytest.raises(WitnessVerificationError, match="chain_hash"):
        verify_quicknet_pulse(PULSE_42, 42, chain_hash=QUICKNET_PROFILE.chain_hash.upper())
    with pytest.raises(WitnessVerificationError, match="DrandPulse"):
        verify_quicknet_pulse({"round": 42, "signature": ROUND_42_SIGNATURE}, 42)


@pytest.mark.parametrize(
    "encoding",
    [
        bytes([bytes.fromhex(ROUND_42_SIGNATURE)[0] & 0x7F])
        + bytes.fromhex(ROUND_42_SIGNATURE)[1:],
        bytes.fromhex("e0" + "00" * 47),
        bytes.fromhex("c0" + "00" * 46 + "01"),
        bytes.fromhex("9f" + "ff" * 47),
        bytes.fromhex(ROUND_42_SIGNATURE)[:47],
        bytes.fromhex(ROUND_42_SIGNATURE) + b"\x00",
        bytearray(bytes.fromhex(ROUND_42_SIGNATURE)),
    ],
    ids=[
        "compression_flag_cleared",
        "infinity_with_sign_bit",
        "infinity_with_nonzero_tail",
        "x_not_below_field_modulus",
        "47_bytes",
        "49_bytes",
        "bytearray",
    ],
)
def test_non_canonical_g1_encodings_are_rejected(encoding):
    with pytest.raises(WitnessVerificationError):
        verify_bls_g1_signature(
            signature=encoding,
            message=round_message(42),
            public_key=bytes.fromhex(QUICKNET_PROFILE.public_key),
            dst=PINNED_DST,
        )


def test_negated_signature_is_a_valid_point_that_does_not_verify():
    raw = bytes.fromhex(ROUND_42_SIGNATURE)
    negated = bytes([raw[0] ^ 0x20]) + raw[1:]  # flip the y-sign bit: the point -S
    with pytest.raises(WitnessVerificationError, match="does not verify"):
        verify_bls_g1_signature(
            signature=negated,
            message=round_message(42),
            public_key=bytes.fromhex(QUICKNET_PROFILE.public_key),
            dst=PINNED_DST,
        )
    assert not ecc_verify_signature(
        negated, round_message(42), bytes.fromhex(QUICKNET_PROFILE.public_key), PINNED_DST
    )


def test_reserialization_mismatch_is_rejected(monkeypatch):
    """A backend that decodes to a different canonical form must not be trusted."""
    import pyblst

    class Reencoded:
        @staticmethod
        def uncompress(raw):
            return Reencoded()

        def compress(self):
            return bytes.fromhex(ROUND_1_SIGNATURE)

    monkeypatch.setattr(pyblst, "BlstP1Element", Reencoded)
    with pytest.raises(WitnessVerificationError, match="canonical"):
        verify_quicknet_pulse(PULSE_42, 42)


def test_backend_rejection_is_final_no_fallback(monkeypatch):
    """A False from pyblst raises; nothing retries the pulse in another library."""
    import pyblst

    before = {name for name in sys.modules if name.startswith("py_ecc")}
    monkeypatch.setattr(pyblst, "final_verify", lambda a, b: False)
    with pytest.raises(WitnessVerificationError, match="does not verify"):
        verify_quicknet_pulse(PULSE_42, 42)
    monkeypatch.setattr(pyblst, "final_verify", lambda a, b: 1)  # truthy but not True
    with pytest.raises(WitnessVerificationError, match="does not verify"):
        verify_quicknet_pulse(PULSE_42, 42)

    def boom(a, b):
        raise RuntimeError("backend exploded")

    monkeypatch.setattr(pyblst, "final_verify", boom)
    with pytest.raises(WitnessVerificationError, match="failed to run"):
        verify_quicknet_pulse(PULSE_42, 42)
    assert {name for name in sys.modules if name.startswith("py_ecc")} == before


def test_production_package_never_imports_py_ecc_and_imports_are_side_effect_free():
    sources = sorted((ROOT / "src" / "fermi_desk").rglob("*.py"))
    assert len(sources) > 10
    for path in sources:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert "py_ecc" not in imported, path
        assert "import_module" not in path.read_text(encoding="utf-8"), path
    probe = (
        "import sys\n"
        "import fermi_desk.intake\n"
        "assert not [m for m in sys.modules if m.startswith('fermi_desk.intake.')], 'eager'\n"
        "import fermi_desk.cli\n"
        "loaded = [m for m in sys.modules if m.split('.')[0] in ('pyblst', 'py_ecc')]\n"
        "loaded += [m for m in sys.modules if m.startswith('fermi_desk.intake.')]\n"
        "assert not loaded, loaded\n"
        "from fermi_desk.intake import drand, sampler, witness, artifact_validator\n"
        "assert 'pyblst' not in sys.modules, 'pyblst must load lazily, at first verification'\n"
        "drand.verify_quicknet_pulse(drand.DrandPulse(42, sys.argv[1]), 42)\n"
        "assert 'pyblst' in sys.modules\n"
        "assert not [m for m in sys.modules if m.startswith('py_ecc')]\n"
        "print('clean')\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe, ROUND_42_SIGNATURE],
        capture_output=True,
        text=True,
        cwd=Path(ROOT),
        timeout=180,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "clean"


# ------------------------------------------------------------------------ time witness
def test_witness_round_targets_from_the_brief():
    # target = created_at + 1800; rounds are scheduled at genesis + 3 * (r - 1).
    assert first_round_at_or_after_ns((GENESIS + 3000) * NS) == 1001
    assert first_round_at_or_after_ns((GENESIS + 3001) * NS) == 1002
    assert first_round_at_or_after_ns((GENESIS + 3000) * NS + 1000) == 1002  # + 1 microsecond
    assert first_round_at_or_after_ns((GENESIS + 3000) * NS + 1) == 1002  # + 1 nanosecond
    assert select_witness_round(GENESIS + 3000 - 1800) == 1001
    assert select_witness_round(GENESIS + 3001 - 1800) == 1002
    assert round_time_unix_s(1001) == GENESIS + 3000


def test_witness_round_from_rfc3339_timestamps_with_exact_subsecond_ceiling():
    assert select_witness_round(CREATED_AT_FOR_ROUND_42) == 42
    assert select_witness_round("2023-08-23T14:41:30.000Z") == 42
    assert select_witness_round("2023-08-23T14:41:30.000000000Z") == 42
    assert select_witness_round("2023-08-23T14:41:30.000001Z") == 43  # one microsecond late
    assert select_witness_round("2023-08-23T14:41:30.000000001Z") == 43  # one nanosecond late
    assert select_witness_round("2023-08-23T14:41:29.999999999Z") == 42
    assert select_witness_round("2023-08-23T14:41:27.000000001Z") == 42
    assert select_witness_round("2023-08-23T14:41:27Z") == 41
    # At or before genesis - 1800 s the answer is round 1 (the max(0, ...) clamp).
    assert select_witness_round("2023-08-23T14:39:27Z") == 1
    assert select_witness_round("2001-01-01T00:00:00Z") == 1
    assert select_witness_round(GENESIS - 1800 + 1) == 2
    # A longer wait is allowed; a shorter one is not.
    assert select_witness_round(GENESIS, min_delay_seconds=3600) == 1201
    for delay in (0, 1799, -1800, True, 1800.0, "1800"):
        with pytest.raises(WitnessVerificationError):
            select_witness_round(GENESIS, min_delay_seconds=delay)


def test_witness_round_brackets_the_target_for_every_offset():
    """time(r) >= target and time(r - 1) < target, exactly, across second and sub-second offsets."""
    for whole in range(0, 40):
        for nanos in (0, 1, 999_999, 1_000_000, 500_000_000, 999_999_999):
            target_ns = (GENESIS + whole) * NS + nanos
            r = first_round_at_or_after_ns(target_ns)
            assert round_time_unix_s(r) * NS >= target_ns
            if r > 1:
                assert round_time_unix_s(r - 1) * NS < target_ns
            if nanos == 0:  # the brief's integer formula
                assert r == 1 + max(0, (whole + 2) // 3)


@pytest.mark.parametrize(
    "value",
    [
        1692801690.0,
        True,
        None,
        "2023-08-23T14:41:30",
        "2023-08-23T14:41:30z",
        "2023-08-23t14:41:30Z",
        "2023-08-23 14:41:30Z",
        "2023-08-23T14:41:30+00:00",
        "2023-08-23T14:41:30.Z",
        "2023-08-23T14:41:30.0000000001Z",
        "2023-02-30T00:00:00Z",
        "2023-08-23T14:41:60Z",
        "2023-08-23T24:00:00Z",
        "２０２３-08-23T14:41:30Z",  # noqa: RUF001 (fullwidth digits)
        " 2023-08-23T14:41:30Z",
        "2023-08-23T14:41:30Z\n",
    ],
    ids=lambda v: repr(v)[:28],
)
def test_witness_time_input_is_strict(value):
    with pytest.raises(WitnessVerificationError):
        select_witness_round(value)


def test_round_selection_has_no_contributor_time_parameter():
    """Anti-backdating, structurally: the only time input is the server timestamp."""
    assert list(inspect.signature(select_witness_round).parameters) == [
        "server_created_at_utc",
        "min_delay_seconds",
    ]
    with pytest.raises(TypeError):
        select_witness_round(CREATED_AT_FOR_ROUND_42, frozen_at_utc="2020-01-01T00:00:00Z")
    # Neither the frozen spec nor the witnessed assignment can even carry the field.
    assert "frozen_at_utc" not in Phase0MissionSpec.model_fields
    assert "frozen_at_utc" not in WitnessedAssignment.model_fields


def test_backdated_frozen_at_utc_cannot_change_the_round_or_the_drawn_cones():
    """Acceptance (V0_3_SPEC Sec. 10): altering a contributor's frozen_at_utc moves nothing."""
    outcomes = []
    for claimed in (None, "2026-11-28T11:00:00Z", "2019-01-01T00:00:00Z", "2023-08-23T14:00:00Z"):
        bundle = Bundle("1_archival")
        bundle.frozen_at_utc = claimed
        bundle.build()
        verdict = validate_envelope(
            [_entry(p, raw) for p, raw in bundle.files.items()], bundle.files.__getitem__
        )
        assert verdict.ok, verdict.errors
        outcomes.append(
            (
                bundle.assignment["drand_round"],
                bundle.assignment["derived_seed_sha256"],
                tuple(bundle.assignment["assigned_cones"]),
                bundle.assignment["freeze_sha256"],
            )
        )
    assert len(set(outcomes)) == 1
    assert outcomes[0][0] == 42


def _entry(path: str, raw: bytes):
    from fermi_desk.intake.artifact_validator import EnvelopeEntry

    return EnvelopeEntry(path, "file", len(raw))


def test_backdated_or_cherry_picked_round_is_rejected_even_with_a_valid_signature():
    """Round 1 is a genuine, validly signed pulse; it is simply not this push's witness."""
    bundle = Bundle("1_archival").build()
    spec_raw = bundle.files[f"{bundle.root}/mission_spec.json"]
    spec = Phase0MissionSpec.model_validate_json(spec_raw)
    spec_sha256 = hashlib.sha256(spec_raw).hexdigest()
    good = WitnessedAssignment.model_validate(bundle.assignment)
    assert verify_witnessed_assignment(good, spec, spec_sha256=spec_sha256).cone_ids == tuple(
        good.assigned_cones
    )

    def with_changes(**changes):
        return WitnessedAssignment.model_validate({**bundle.assignment, **changes})

    # An earlier, already-public round relabelled as this assignment's round.
    backdated = with_changes(
        drand_round=1, drand_signature=ROUND_1_SIGNATURE, drand_randomness=ROUND_1_RANDOMNESS
    )
    with pytest.raises(WitnessVerificationError, match="not the witness round 42"):
        verify_witnessed_assignment(backdated, spec, spec_sha256=spec_sha256)
    # Moving the server timestamp moves the required round away from the signed one.
    for created in ("2023-08-23T14:41:30.000000001Z", "2023-08-23T14:39:27Z"):
        with pytest.raises(WitnessVerificationError, match="not the witness round"):
            verify_witnessed_assignment(
                with_changes(server_created_at_utc=created), spec, spec_sha256=spec_sha256
            )
    # Every other link of the chain is recomputed too.
    tampered = {
        "freeze_sha256": "00" * 32,
        "drand_scheme_id": WRONG_SCHEME,
        "drand_chain_hash": "00" * 32,
        "drand_randomness": "00" * 32,
        "derived_seed_sha256": "00" * 32,
        "pool_sha256": "00" * 32,
        "assigned_cones": list(reversed(good.assigned_cones)),
        "assignment_id": "draw-2",
        "job_id": "another_job",
    }
    for field, value in tampered.items():
        with pytest.raises(WitnessVerificationError):
            verify_witnessed_assignment(
                with_changes(**{field: value}), spec, spec_sha256=spec_sha256
            )
    # A spec edited after the freeze no longer matches the witnessed digest.
    with pytest.raises(WitnessVerificationError, match="freeze_sha256"):
        verify_witnessed_assignment(good, spec, spec_sha256=hashlib.sha256(b"edited").hexdigest())


# ---------------------------------------------------------------- seed derivation
def test_length_prefixed_seed_golden_vector():
    randomness = verify_quicknet_pulse(PULSE_42, 42, require_randomness=True)
    seed = derive_assignment_seed(
        "fermi-desk/v0.3/p0", "fixture", "1", bytes(32), QUICKNET_CHAIN_HASH_BYTES, 42, randomness
    )
    assert seed.hex() == GOLDEN_SEED
    # The same preimage written out by hand: u32be(len) || bytes for each of the 7 fields.
    by_hand = b"".join(
        len(f).to_bytes(4, "big") + f
        for f in (
            b"fermi-desk/v0.3/p0",
            b"fixture",
            b"1",
            bytes(32),
            bytes.fromhex("52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"),
            (42).to_bytes(8, "big"),
            bytes.fromhex(ROUND_42_RANDOMNESS),
        )
    )
    assert hashlib.sha256(by_hand).hexdigest() == GOLDEN_SEED
    assert len(by_hand) == 7 * 4 + 18 + 7 + 1 + 32 + 32 + 8 + 32
    assert sampler.PROTOCOL_VERSION == "fermi-desk/v0.3/p0"


def test_seed_framing_is_unambiguous_and_every_field_matters():
    base = dict(
        protocol_version="fermi-desk/v0.3/p0",
        job_id="fixture",
        assignment_id="1",
        freeze_sha256=bytes(32),
        chain_hash=QUICKNET_CHAIN_HASH_BYTES,
        round=42,
        verified_randomness=bytes.fromhex(ROUND_42_RANDOMNESS),
    )
    golden = derive_assignment_seed(**base)
    assert golden.hex() == GOLDEN_SEED
    changed = dict(
        protocol_version="fermi-desk/v0.3/p1",
        job_id="fixturf",
        assignment_id="2",
        freeze_sha256=bytes(31) + b"\x01",
        chain_hash=bytes(32),
        round=43,
        verified_randomness=bytes.fromhex(ROUND_1_RANDOMNESS),
    )
    seeds = {golden}
    for field, value in changed.items():
        seeds.add(derive_assignment_seed(**{**base, field: value}))
    assert len(seeds) == 8
    # Without length prefixes these two would hash the same concatenated bytes.
    assert derive_assignment_seed(**{**base, "job_id": "ab", "assignment_id": "c"}) != (
        derive_assignment_seed(**{**base, "job_id": "a", "assignment_id": "bc"})
    )
    assert frame_fields([b"ab", b"c"]) != frame_fields([b"a", b"bc"])
    assert frame_fields([b"", b"x"]) == b"\x00\x00\x00\x00\x00\x00\x00\x01x"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("protocol_version", ""),
        ("protocol_version", "has space"),
        ("job_id", "naïve"),
        ("job_id", b"fixture"),
        ("assignment_id", 1),
        ("assignment_id", "x" * 129),
        ("freeze_sha256", bytes(31)),
        ("freeze_sha256", "00" * 32),
        ("chain_hash", bytearray(32)),
        ("round", True),
        ("round", 0),
        ("round", 2**64),
        ("round", 42.0),
        ("verified_randomness", bytes(33)),
    ],
)
def test_seed_inputs_are_strict(field, value):
    base = dict(
        protocol_version="fermi-desk/v0.3/p0",
        job_id="fixture",
        assignment_id="1",
        freeze_sha256=bytes(32),
        chain_hash=QUICKNET_CHAIN_HASH_BYTES,
        round=42,
        verified_randomness=bytes(32),
    )
    with pytest.raises(WitnessVerificationError):
        derive_assignment_seed(**{**base, field: value})


# ------------------------------------------------------------------- cone sampler
def _pool(n: int = 12) -> list[ConeCandidate]:
    return [ConeCandidate(**cone) for cone in cone_pool(n)]


def _reference_draw(seed: bytes, cones: list[tuple[str, str, str, str]], k: int):
    """Straight-line re-implementation of the documented algorithm, for cross-checking."""
    ordered = sorted(cones, key=lambda c: tuple(part.encode("ascii") for part in c))
    tag = b"fermi-desk/v0.3/p0/cone-pool"
    h = hashlib.sha256(len(tag).to_bytes(4, "big") + tag + len(ordered).to_bytes(4, "big"))
    for cone in ordered:
        for part in cone:
            raw = part.encode("ascii")
            h.update(len(raw).to_bytes(4, "big") + raw)
    words: list[int] = []
    counter = 0
    picked = []
    items = [c[0] for c in ordered]
    for i in range(k):
        m = len(items) - i
        limit = (2**64 // m) * m
        while True:
            if not words:
                block = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
                words = [int.from_bytes(block[o : o + 8], "big") for o in (0, 8, 16, 24)]
                counter += 1
            word = words.pop(0)
            if word < limit:
                break
        j = i + word % m
        items[i], items[j] = items[j], items[i]
        picked.append(items[i])
    return h.hexdigest(), tuple(picked)


def test_cone_sampler_golden_vector_end_to_end_from_verified_round_42():
    randomness = verify_quicknet_pulse(PULSE_42, 42, require_randomness=True)
    seed = derive_assignment_seed(
        "fermi-desk/v0.3/p0", "fixture", "1", bytes(32), QUICKNET_CHAIN_HASH_BYTES, 42, randomness
    )
    draw = sample_cones_from_seed(seed, _pool(), 6)
    assert draw.pool_sha256 == GOLDEN_POOL_SHA256
    assert draw.cone_ids == GOLDEN_DRAW
    assert draw.n_pool == 12
    assert pool_digest(_pool()).hex() == GOLDEN_POOL_SHA256
    tuples = [(c.cone_id, c.ra_deg, c.dec_deg, c.radius_deg) for c in _pool()]
    assert _reference_draw(seed, tuples, 6) == (GOLDEN_POOL_SHA256, GOLDEN_DRAW)
    # A prefix of a longer draw is the shorter draw (partial Fisher-Yates).
    assert sample_cones_from_seed(seed, _pool(), 3).cone_ids == GOLDEN_DRAW[:3]
    full = sample_cones_from_seed(seed, _pool(), 12).cone_ids
    assert full[:6] == GOLDEN_DRAW and sorted(full) == sorted(c.cone_id for c in _pool())


def test_cone_draw_is_invariant_to_the_order_the_pool_is_supplied_in():
    seed = bytes.fromhex(GOLDEN_SEED)
    pool = _pool()
    rng = np.random.default_rng(42)
    orders = [list(reversed(pool))] + [[pool[i] for i in rng.permutation(12)] for _ in range(5)]
    for shuffled in orders:
        draw = sample_cones_from_seed(seed, shuffled, 6)
        assert draw.cone_ids == GOLDEN_DRAW
        assert draw.pool_sha256 == GOLDEN_POOL_SHA256


def test_cone_draw_matches_the_reference_implementation_for_many_seeds_and_sizes():
    for i in range(60):
        seed = hashlib.sha256(b"sampler-test" + i.to_bytes(4, "big")).digest()
        n = 1 + i % 17
        k = 1 + (i * 7) % n
        pool = _pool(n)
        tuples = [(c.cone_id, c.ra_deg, c.dec_deg, c.radius_deg) for c in pool]
        draw = sample_cones_from_seed(seed, pool, k)
        assert (draw.pool_sha256, draw.cone_ids) == _reference_draw(seed, tuples, k)
        assert len(set(draw.cone_ids)) == k


def test_pool_digest_changes_with_any_cone_field():
    base = pool_digest(_pool())
    for field, value in (("ra_deg", "1.5"), ("dec_deg", "-1.5"), ("radius_deg", "0.5")):
        pool = _pool()
        pool[3] = dataclasses.replace(pool[3], **{field: value})
        assert pool_digest(pool) != base
    assert pool_digest(_pool(11)) != base


def test_every_cone_is_reachable_and_first_draws_are_roughly_uniform():
    counts = dict.fromkeys((c.cone_id for c in _pool(8)), 0)
    for i in range(2000):
        seed = hashlib.sha256(b"uniformity" + i.to_bytes(4, "big")).digest()
        counts[sample_cones_from_seed(seed, _pool(8), 1).cone_ids[0]] += 1
    assert min(counts.values()) > 180 and max(counts.values()) < 320  # expectation 250


def test_uniform_index_rejects_biased_words_and_uses_u64_big_endian_blocks():
    # m = 3: limit = floor(2**64 / 3) * 3 = 2**64 - 1, so the single word 2**64 - 1 is rejected.
    words = iter([2**64 - 1, 2**64 - 1, 7])
    assert uniform_index_below(3, lambda: next(words)) == 1
    # m = 2**63 + 1: limit = m, so every word >= m is rejected.
    m = 2**63 + 1
    words = iter([m, 2**64 - 1, m - 1])
    assert uniform_index_below(m, lambda: next(words)) == m - 1
    assert uniform_index_below(1, lambda: 12345) == 0
    for bad in (0, -1, True, 2**64, 1.0):
        with pytest.raises(WitnessVerificationError):
            uniform_index_below(bad, lambda: 0)
    with pytest.raises(WitnessVerificationError):
        uniform_index_below(3, lambda: 2**64)
    seed = bytes.fromhex(GOLDEN_SEED)
    next_word = sha256_word_stream(seed)
    got = [next_word() for _ in range(9)]
    expected = []
    for counter in range(3):
        block = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
        expected += [int.from_bytes(block[o : o + 8], "big") for o in (0, 8, 16, 24)]
    assert got == expected[:9]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("ra_deg", "NaN"),
        ("ra_deg", "inf"),
        ("dec_deg", "-Infinity"),
        ("ra_deg", "1e2"),
        ("ra_deg", "10.50"),
        ("ra_deg", "010"),
        ("ra_deg", "+10"),
        ("dec_deg", "-0"),
        ("ra_deg", "10."),
        ("ra_deg", ".5"),
        ("ra_deg", "360"),
        ("ra_deg", "-1"),
        ("dec_deg", "90.5"),
        ("dec_deg", "-91"),
        ("radius_deg", "0"),
        ("radius_deg", "181"),
        ("ra_deg", 10.5),
        ("ra_deg", "1.0000000000001"),
        ("cone_id", "Cone_00"),
        ("cone_id", "cône"),
        ("cone_id", ""),
    ],
)
def test_pool_rejects_non_finite_non_canonical_and_out_of_range_cones(field, value):
    pool = _pool()
    pool[0] = dataclasses.replace(pool[0], **{field: value})
    with pytest.raises(WitnessVerificationError):
        sample_cones_from_seed(bytes(32), pool, 2)
    with pytest.raises(WitnessVerificationError):
        pool_digest(pool)


def test_pool_rejects_duplicate_ids_empty_pools_and_bad_draw_sizes():
    pool = _pool()
    with pytest.raises(WitnessVerificationError, match="duplicate cone_id 'cone_03'"):
        sample_cones_from_seed(bytes(32), [*pool, dataclasses.replace(pool[3], ra_deg="1")], 2)
    with pytest.raises(WitnessVerificationError, match="empty"):
        sample_cones_from_seed(bytes(32), [], 1)
    for n_cones in (0, 13, -1, True, 2.0, "2"):
        with pytest.raises(WitnessVerificationError):
            sample_cones_from_seed(bytes(32), pool, n_cones)
    for seed in (bytes(31), bytes(33), "00" * 32, bytearray(32)):
        with pytest.raises(WitnessVerificationError):
            sample_cones_from_seed(seed, pool, 2)
    with pytest.raises(WitnessVerificationError):
        sample_cones_from_seed(bytes(32), [("cone_00", "0", "0", "1")], 1)
    assert issubclass(WitnessVerificationError, IntakeError)
