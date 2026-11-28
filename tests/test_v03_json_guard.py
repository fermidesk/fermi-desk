"""v0.3.0a (P0-A): bounded streaming JSON pre-parser (fermi_desk.intake.json_guard).

Covers every policy cap exactly at and one over the limit, chunk-boundary independence
(1-, 2- and 3-byte chunks splitting multi-byte UTF-8, surrogate pairs, escapes and
exponents), and the fail-closed rejections of V0_3_SPEC Sec. 4.2 stage 5. 100% offline.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math

import numpy as np
import pytest
from pydantic import BaseModel, ConfigDict

from fermi_desk.errors import IntakeError, JsonGuardError
from fermi_desk.intake.json_guard import (
    DEFAULT_CHUNK_BYTES,
    P0_JSON_GUARD_POLICY,
    JsonGuardPolicy,
    JsonStreamGuard,
    parse_guarded_json,
    stream_validate_json_bytes,
    validate_guarded_model,
)

POLICY = P0_JSON_GUARD_POLICY
CHUNKINGS = (1, 2, 3, 7, DEFAULT_CHUNK_BYTES)


def outcome(data: bytes, chunk: int = DEFAULT_CHUNK_BYTES, policy: JsonGuardPolicy = POLICY):
    """('ok', None) or (error code, byte offset) for one document and one chunk size."""
    try:
        stream_validate_json_bytes(data, policy, chunk_bytes=chunk)
    except JsonGuardError as exc:
        return exc.code, exc.offset
    return "ok", None


def code(data: bytes, chunk: int = DEFAULT_CHUNK_BYTES, policy: JsonGuardPolicy = POLICY) -> str:
    return outcome(data, chunk, policy)[0]


def nested(depth: int) -> bytes:
    """An object nested ``depth`` containers deep (the root counts as 1)."""
    return b'{"a":' * (depth - 1) + b"{}" + b"}" * (depth - 1)


# ------------------------------------------------------------------------- policy
def test_policy_defaults_are_the_audited_p0_values_and_hash_is_pinned():
    assert dataclasses.asdict(POLICY) == {
        "max_file_bytes": 4_999_999,
        "max_depth": 16,
        "max_object_members": 128,
        "max_array_elements": 16_384,
        "max_value_nodes": 100_000,
        "max_string_utf8_bytes": 4_096,
        "max_key_utf8_bytes": 128,
        "max_number_token_bytes": 64,
        "max_decimal_exponent": 308,
        "require_root_object": True,
    }
    canonical = (
        b'{"max_array_elements":16384,"max_decimal_exponent":308,"max_depth":16,'
        b'"max_file_bytes":4999999,"max_key_utf8_bytes":128,"max_number_token_bytes":64,'
        b'"max_object_members":128,"max_string_utf8_bytes":4096,"max_value_nodes":100000,'
        b'"require_root_object":true}'
    )
    assert POLICY.canonical_bytes() == canonical
    assert POLICY.policy_sha256 == hashlib.sha256(canonical).hexdigest()
    assert POLICY.policy_sha256 == (
        "3e4c6aaaf3657ceab801a37dd6f337290480ff4483878f8a5689de560a321d5f"
    )
    assert JsonGuardPolicy() == POLICY
    assert dataclasses.replace(POLICY, max_depth=17).policy_sha256 != POLICY.policy_sha256


def test_policy_is_immutable_and_validates_its_fields():
    with pytest.raises(dataclasses.FrozenInstanceError):
        POLICY.max_depth = 99  # type: ignore[misc]
    for change in (
        {"max_depth": 0},
        {"max_depth": True},
        {"max_file_bytes": -1},
        {"max_string_utf8_bytes": 4096.0},
        {"max_decimal_exponent": -1},
        {"require_root_object": 1},
    ):
        with pytest.raises(JsonGuardError) as err:
            dataclasses.replace(POLICY, **change)
        assert err.value.code == "invalid_policy"
    assert dataclasses.replace(POLICY, max_decimal_exponent=0).max_decimal_exponent == 0
    assert issubclass(JsonGuardError, IntakeError)


def test_report_binds_the_exact_bytes_and_counts():
    data = b'{"a": [1, 2, {"b": null}], "c": "x"}'
    report = stream_validate_json_bytes(data)
    assert report.total_bytes == len(data)
    assert report.sha256 == hashlib.sha256(data).hexdigest()
    assert report.value_nodes == 7  # root, array, 1, 2, inner object, null, "x"
    assert report.max_depth == 3
    assert report.policy_sha256 == POLICY.policy_sha256


# ---------------------------------------------------- every cap: exactly at, one over
def test_cap_file_bytes():
    at = b"{}" + b" " * (POLICY.max_file_bytes - 2)
    assert len(at) == 4_999_999
    assert code(at) == "ok"
    assert outcome(at + b" ") == ("file_too_large", 4_999_999)
    assert len(at + b" ") == 5_000_000


def test_cap_depth():
    assert code(nested(16)) == "ok"
    assert code(nested(17)) == "too_deep"
    arrays_15 = b'{"a":' + b"[" * 15 + b"]" * 15 + b"}"
    arrays_16 = b'{"a":' + b"[" * 16 + b"]" * 16 + b"}"
    assert code(arrays_15) == "ok"  # root object + 15 arrays = depth 16
    assert code(arrays_16) == "too_deep"
    assert stream_validate_json_bytes(nested(16)).max_depth == 16
    # Scalars inside the deepest container do not add a level.
    assert code(b'{"a":' * 15 + b'{"k":[],"v":1}' + b"}" * 15) == "too_deep"
    assert code(b'{"a":' * 15 + b'{"k":"s","v":1}' + b"}" * 15) == "ok"


def _object(n: int) -> bytes:
    return b"{" + b",".join(b'"k%d":%d' % (i, i) for i in range(n)) + b"}"


def test_cap_object_members():
    assert code(_object(128)) == "ok"
    assert code(_object(129)) == "too_many_members"
    # The cap is per object, not per document.
    two = b'{"x":' + _object(128) + b',"y":' + _object(128) + b"}"
    assert code(two) == "ok"


def _array(n: int) -> bytes:
    return b"[" + b",".join([b"1"] * n) + b"]"


def test_cap_array_elements():
    assert code(b'{"a":' + _array(16_384) + b"}") == "ok"
    assert code(b'{"a":' + _array(16_385) + b"}") == "array_too_long"
    assert code(b'{"a":' + _array(16_384) + b',"b":' + _array(16_384) + b"}") == "ok"


def test_cap_total_value_nodes():
    def doc(last: int) -> bytes:
        arrays = [_array(16_384)] * 6 + [_array(last)]
        return b"{" + b",".join(b'"a%d":%s' % (i, a) for i, a in enumerate(arrays)) + b"}"

    at = doc(1_688)  # 1 root + 7 arrays + 6 * 16,384 + 1,688 scalars = 100,000 nodes
    assert stream_validate_json_bytes(at).value_nodes == 100_000
    assert code(doc(1_689)) == "too_many_values"
    # Keys are not value nodes.
    assert stream_validate_json_bytes(_object(128)).value_nodes == 129


def test_cap_string_utf8_bytes_counts_decoded_bytes():
    def doc(body: bytes) -> bytes:
        return b'{"s":"' + body + b'"}'

    assert code(doc(b"x" * 4096)) == "ok"
    assert code(doc(b"x" * 4097)) == "string_too_long"
    e_acute = "é".encode()  # 2 bytes
    assert code(doc(e_acute * 2048)) == "ok"
    assert code(doc(e_acute * 2048 + b"x")) == "string_too_long"
    # An escape counts as the UTF-8 length of what it decodes to, not its 6 raw bytes.
    assert code(doc(rb"\u00e9" * 2048)) == "ok"
    assert code(doc(rb"\u00e9" * 2048 + rb"\n")) == "string_too_long"
    # A surrogate pair is combined first: 12 raw bytes -> one 4-byte code point.
    pair = rb"\ud83d\ude00"
    assert code(doc(pair * 1024)) == "ok"
    assert code(doc(pair * 1024 + b"x")) == "string_too_long"
    assert code(doc("😀".encode() * 1024)) == "ok"
    assert code(doc("😀".encode() * 1024 + b"x")) == "string_too_long"
    assert code(doc(b"x" * 4095 + rb"\t")) == "ok"
    assert code(doc(b"x" * 4095 + rb"\u00e9")) == "string_too_long"


def test_cap_key_utf8_bytes():
    def doc(key: bytes) -> bytes:
        return b'{"' + key + b'":1}'

    assert code(doc(b"k" * 128)) == "ok"
    assert code(doc(b"k" * 129)) == "key_too_long"
    assert code(doc("é".encode() * 64)) == "ok"
    assert code(doc("é".encode() * 64 + b"k")) == "key_too_long"
    assert code(doc(rb"\u00e9" * 64)) == "ok"
    assert code(doc(rb"\u00e9" * 65)) == "key_too_long"
    # A long string value is fine where a long key is not.
    assert code(b'{"k":"' + b"k" * 129 + b'"}') == "ok"


def test_cap_number_token_bytes():
    def doc(token: bytes) -> bytes:
        return b'{"n":' + token + b"}"

    assert code(doc(b"1" + b"0" * 63)) == "ok"
    assert code(doc(b"1" + b"0" * 64)) == "number_too_long"
    assert code(doc(b"0." + b"3" * 62)) == "ok"
    assert code(doc(b"0." + b"3" * 63)) == "number_too_long"
    assert code(doc(b"-" + b"9" * 63)) == "ok"
    assert code(doc(b"-" + b"9" * 64)) == "number_too_long"


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        (b"1e308", "ok"),
        (b"1e-308", "ok"),
        (b"1E+308", "ok"),
        (b"1.5e-308", "ok"),
        (b"1e309", "exponent_too_large"),
        (b"1e-309", "exponent_too_large"),
        (b"1E+309", "exponent_too_large"),
        (b"0e309", "exponent_too_large"),
        (b"0e99999999999999999999", "exponent_too_large"),
        (b"1e-99999999999999999999", "exponent_too_large"),
        (b"9e308", "number_overflow"),
        (b"-9e308", "number_overflow"),
        (b"17976931348623159e292", "number_overflow"),  # rounds up past the largest double
        (b"17976931348623158e292", "ok"),  # rounds down to the largest double
        (b"1.7976931348623157e308", "ok"),
        (b"5e-324", "exponent_too_large"),
    ],
)
def test_cap_decimal_exponent_and_finiteness(token, expected):
    assert code(b'{"n":' + token + b"}") == expected
    if expected == "ok":
        assert math.isfinite(json.loads(token))


# -------------------------------------------------------------- accepted documents
VALID_DOCS = [
    b"{}",
    b'  {\t"a"\r\n:\n1 } \n',
    b'{"a":[],"b":{},"c":[{}],"d":[[]]}',
    b'{"t":true,"f":false,"n":null}',
    b'{"n":[0,-0,1,-1,0.5,-0.5,1e5,1E5,1e+5,1e-5,-1.5E-3,12345678901234567890]}',
    '{"s":"é ü ñ"}'.encode(),  # 2-byte sequences
    '{"s":"€ 日本語"}'.encode(),  # 3-byte sequences
    '{"s":"😀 𝄞"}'.encode(),  # 4-byte sequences
    b'{"s":"\\ud83d\\ude00 \\uD834\\uDD1E"}',  # surrogate pairs, both hex cases
    b'{"s":"quote \\" backslash \\\\ slash \\/ \\b\\f\\n\\r\\t"}',
    b'{"s":"braces } ] { [ , : inside a string"}',
    b'{"s":"\\u0041\\u00e9\\u20ac\\uffff"}',
    b'{"s":"ends with backslash \\\\"}',
    b'{"s":"\\\\\\"\\\\"}',
    b'{"":0," ":1}',
    '{"é":1,"e\\u0301":2}'.encode(),  # different code points: no normalisation applied
    b'{"a":{"a":{"a":1}},"b":{"a":2}}',  # the same key in different objects
    b'{"s":"\x7f"}',  # DEL is not a control character under RFC 8259
    b'{"nested":[1,[2,[3,[4,{"k":[5]}]]]]}',
]


@pytest.mark.parametrize("data", VALID_DOCS, ids=lambda d: repr(d)[:36])
def test_valid_documents_pass_at_every_chunk_size_and_agree_with_json_loads(data):
    for chunk in CHUNKINGS:
        assert outcome(data, chunk) == ("ok", None), chunk
    parsed = json.loads(data)
    assert isinstance(parsed, dict)
    assert parse_guarded_json(data) == parsed


# -------------------------------------------------------------- rejected documents
INVALID_DOCS = [
    # encoding
    (b"\xef\xbb\xbf{}", "byte_order_mark"),
    (b"\xff\xfe{\x00}\x00", "byte_order_mark"),
    (b"\xfe\xff\x00{\x00}", "byte_order_mark"),
    (b"\x00\x00\xfe\xff\x00\x00\x00{", "raw_nul"),
    ('{"a":1}'.encode("utf-16-le"), "raw_nul"),
    ('{"a":1}'.encode("utf-32-be"), "raw_nul"),
    (b'{"a":"x\x00y"}', "raw_nul"),
    (b'{"a":1}\x00', "raw_nul"),
    (b'{"a"\x00:1}', "raw_nul"),
    (b'{"a":"\\\x00"}', "raw_nul"),
    (b'{"a":"\\u0000"}', "escaped_nul"),
    (b'{"\\u0000":1}', "escaped_nul"),
    (b'{"a":"\xc0\x80"}', "invalid_utf8"),  # overlong NUL
    (b'{"a":"\x80"}', "invalid_utf8"),  # lone continuation byte
    (b'{"a":"\xe2\x82"}', "invalid_utf8"),  # truncated sequence, flushed at the quote
    (b'{"a":"\xe2\x82\\n"}', "invalid_utf8"),  # truncated sequence, flushed at an escape
    (b'{"a":"\xed\xa0\x80"}', "invalid_utf8"),  # UTF-8 encoded surrogate
    (b'{"a":"\xf5\x80\x80\x80"}', "invalid_utf8"),  # beyond U+10FFFF
    (b'{"a":"\xff"}', "invalid_utf8"),
    (b'{"a":1}\xc2\xa0', "non_ascii_outside_string"),
    (b'{\xc2\xa0"a":1}', "non_ascii_outside_string"),
    # surrogates
    (b'{"a":"\\ud83d"}', "unpaired_surrogate"),
    (b'{"a":"\\ud83dx"}', "unpaired_surrogate"),
    (b'{"a":"\\ud83d\\n"}', "unpaired_surrogate"),
    (b'{"a":"\\ud83d\\u0041"}', "unpaired_surrogate"),
    (b'{"a":"\\ud83d\\ud83d"}', "unpaired_surrogate"),
    (b'{"a":"\\ude00"}', "unpaired_surrogate"),
    (b'{"a":"\\ude00\\ud83d"}', "unpaired_surrogate"),
    (b'{"\\ud800":1}', "unpaired_surrogate"),
    # duplicate keys
    (b'{"a": 1, "a": 2}', "duplicate_key"),
    (b'{"a": 1, "\\u0061": 2}', "duplicate_key"),
    (b'{"\\u0061": 1, "a": 2}', "duplicate_key"),
    ('{"é": 1, "\\u00e9": 2}'.encode(), "duplicate_key"),
    ('{"😀": 1, "\\ud83d\\ude00": 2}'.encode(), "duplicate_key"),
    (b'{"x":{"a":1,"b":2,"a":3}}', "duplicate_key"),
    (b'{"a\\/b":1,"a/b":2}', "duplicate_key"),
    # numbers
    (b'{"n":NaN}', "unexpected_byte"),
    (b'{"n":Infinity}', "unexpected_byte"),
    (b'{"n":-Infinity}', "invalid_number"),
    (b'{"n":nan}', "invalid_literal"),
    (b'{"n":01}', "invalid_number"),
    (b'{"n":-01}', "invalid_number"),
    (b'{"n":00}', "invalid_number"),
    (b'{"n":+1}', "unexpected_byte"),
    (b'{"n":1.}', "invalid_number"),
    (b'{"n":.5}', "unexpected_byte"),
    (b'{"n":1.e5}', "invalid_number"),
    (b'{"n":1e}', "invalid_number"),
    (b'{"n":1e+}', "invalid_number"),
    (b'{"n":1e5.5}', "invalid_number"),
    (b'{"n":1-2}', "invalid_number"),
    (b'{"n":-}', "invalid_number"),
    (b'{"n":0x10}', "unexpected_byte"),
    (b'{"n":1_000}', "unexpected_byte"),
    # structure
    (b'{"a":1} x', "trailing_data"),
    (b"{}{}", "trailing_data"),
    (b"{} {}", "trailing_data"),
    (b'{"a":1}]', "trailing_data"),
    (b"[]", "root_not_object"),
    (b"[{}]", "root_not_object"),
    (b'"x"', "root_not_object"),
    (b"1", "root_not_object"),
    (b"null", "root_not_object"),
    (b"", "empty_document"),
    (b" \n\t ", "empty_document"),
    (b"{", "truncated_document"),
    (b'{"a":1', "truncated_document"),
    (b'{"a":"x', "truncated_document"),
    (b'{"a":"x\\', "truncated_document"),
    (b'{"a":"\\ud83d', "truncated_document"),
    (b'{"a":tru', "truncated_document"),
    (b'{"a":12', "truncated_document"),
    (b'{"a":[1,2', "truncated_document"),
    (b'{"a":1,}', "unexpected_byte"),
    (b'{"a":[1,]}', "unexpected_byte"),
    (b'{,"a":1}', "unexpected_byte"),
    (b'{"a" 1}', "unexpected_byte"),
    (b'{"a":}', "unexpected_byte"),
    (b'{"a":1 "b":2}', "unexpected_byte"),
    (b'{"a":[1 2]}', "unexpected_byte"),
    (b'{"a":[1}', "unexpected_byte"),
    (b'{"a":{]}', "unexpected_byte"),
    (b"{'a':1}", "unexpected_byte"),
    (b"{a:1}", "unexpected_byte"),
    (b'{"a":1} // c', "trailing_data"),
    (b'{/* c */"a":1}', "unexpected_byte"),
    (b'{"a":truE}', "invalid_literal"),
    (b'{"a":True}', "unexpected_byte"),
    (b'{"a":nul}', "invalid_literal"),
    (b'{"a":"line\nbreak"}', "control_character"),
    (b'{"a":"tab\there"}', "control_character"),
    (b'{"a":"\\x41"}', "invalid_escape"),
    (b'{"a":"\\u12G4"}', "invalid_escape"),
    (b'{"a":"\\u12"}', "invalid_escape"),
    (b'{"a":"\\U0041"}', "invalid_escape"),
    (b'{"a":"\\\'"}', "invalid_escape"),
]


@pytest.mark.parametrize(("data", "expected"), INVALID_DOCS, ids=lambda v: repr(v)[:36])
def test_invalid_documents_fail_closed_identically_at_every_chunk_size(data, expected):
    whole = outcome(data)
    assert whole[0] == expected
    for chunk in CHUNKINGS:
        assert outcome(data, chunk) == whole, chunk


def test_first_violation_in_byte_order_wins():
    # The duplicate key (its closing quote is byte 9) is reported even though a NaN and a
    # stray non-ASCII byte follow later in the document.
    data = b'{"a":1,"a":2,"n":NaN}\xef'
    assert outcome(data) == ("duplicate_key", 9)
    for chunk in CHUNKINGS:
        assert outcome(data, chunk) == ("duplicate_key", 9)
    assert outcome(b'{"a":"\xc0' + b"x" * 5000 + b'"}')[0] == "invalid_utf8"


# ------------------------------------------------------------ chunk-boundary stress
STRESS_VALID = (
    '{"k\\u00e9y": "é€😀 \\ud83d\\ude00 \\"q\\" \\\\ } ] {", '
    '"n": [1e+5, -2.5E-3, 0, 12.75e0], "t": true, "f": false, "z": null, '
    '"deep": {"a": [{"b": "日本語\\n"}], "": "\\u20ac"}}'
).encode()

STRESS_INVALID = [
    b'{"a":"\xe2\x82"}',
    b'{"a":"\\ud83d\\u0041"}',
    b'{"a":"\\ud83d\\ude0"}',
    b'{"a": 1, "\\u0061": 2}',
    b'{"n":1e+}',
    b'{"n":1e309}',
    b'{"a":"\\u0000"}',
    b'{"a":"x\\"y" "b":1}',
    b'{"a":"}","a":"{"}',
    '{"a":"é\x00"}'.encode(),
]


def test_chunk_boundary_stress_one_two_and_three_byte_chunks():
    """Every split point of multi-byte UTF-8, surrogate pairs, escapes and exponents."""
    assert json.loads(STRESS_VALID)["k\u00e9y"].startswith("é€😀 😀")
    for chunk in (1, 2, 3):
        assert outcome(STRESS_VALID, chunk) == ("ok", None)
    reference = stream_validate_json_bytes(STRESS_VALID)
    for chunk in (1, 2, 3):
        assert stream_validate_json_bytes(STRESS_VALID, chunk_bytes=chunk) == reference
    for data in STRESS_INVALID:
        whole = outcome(data)
        assert whole[0] != "ok"
        for chunk in (1, 2, 3):
            assert outcome(data, chunk) == whole, (data, chunk)


def test_every_two_way_split_of_a_document_gives_the_same_verdict():
    documents = [STRESS_VALID, *STRESS_INVALID, b'{"a":[1,2,{"b":"\\ud83d\\ude00"}]}']
    for data in documents:
        whole = outcome(data)
        for cut in range(len(data) + 1):
            guard = JsonStreamGuard()
            try:
                guard.feed(data[:cut])
                guard.feed(data[cut:])
                guard.close()
                got = ("ok", None)
            except JsonGuardError as exc:
                got = (exc.code, exc.offset)
            assert got == whole, (data, cut)


def test_seeded_mutations_never_accept_what_json_loads_rejects():
    """Differential check against the standard library, plus chunk-size independence."""
    rng = np.random.default_rng(20261128)
    bases = [STRESS_VALID, b'{"a":[1,2.5,-3e2,"x\\ty",{"b":null,"c":[true,false]}],"d":"\\u00e9"}']
    alphabet = b'{}[]":,\\ \n0123456789-+.eEtfnu"aAxX\x00\x7f\x80\xc3\xa9\xef\xff'
    accepted = rejected = 0
    for _ in range(600):
        data = bytearray(bases[int(rng.integers(len(bases)))])
        for _ in range(int(rng.integers(1, 4))):
            position = int(rng.integers(len(data)))
            action = int(rng.integers(3))
            byte = alphabet[int(rng.integers(len(alphabet)))]
            if action == 0:
                data[position] = byte
            elif action == 1:
                data.insert(position, byte)
            else:
                del data[position]
        raw = bytes(data)
        whole = outcome(raw)
        for chunk in (1, 2, 3):
            assert outcome(raw, chunk) == whole, raw
        if whole[0] != "ok":
            rejected += 1
            continue
        accepted += 1
        seen_duplicates = []

        def pairs(items, seen=seen_duplicates):
            keys = [k for k, _ in items]
            if len(set(keys)) != len(keys):
                seen.append(keys)
            return dict(items)

        parsed = json.loads(raw, object_pairs_hook=pairs, parse_constant=_no_constants)
        assert isinstance(parsed, dict)
        assert not seen_duplicates, raw
    assert accepted > 20 and rejected > 200  # both branches are genuinely exercised


def _no_constants(name):
    raise AssertionError(f"non-finite constant {name} reached the parser")


# ------------------------------------------------------------- API and ordering laws
def test_guard_stays_failed_and_cannot_be_reused():
    guard = JsonStreamGuard()
    with pytest.raises(JsonGuardError) as err:
        guard.feed(b'{"a":NaN}')
    assert err.value.code == "unexpected_byte" and err.value.offset == 5
    for call in (lambda: guard.feed(b"{}"), guard.close):
        with pytest.raises(JsonGuardError) as again:
            call()
        assert again.value.code == "guard_finished"
    done = JsonStreamGuard()
    done.feed(b"{}")
    assert done.close().total_bytes == 2
    with pytest.raises(JsonGuardError):
        done.close()
    with pytest.raises(JsonGuardError):
        done.feed(b" ")


def test_inputs_must_be_immutable_bytes():
    for bad in (bytearray(b"{}"), memoryview(b"{}"), "{}", None, 5):
        with pytest.raises(JsonGuardError) as err:
            stream_validate_json_bytes(bad)
        assert err.value.code == "invalid_input_type"
    for chunk in (0, -1, True, 1.0):
        with pytest.raises(JsonGuardError):
            stream_validate_json_bytes(b"{}", chunk_bytes=chunk)
    with pytest.raises(JsonGuardError):
        JsonStreamGuard().feed("{}")
    with pytest.raises(JsonGuardError):
        JsonStreamGuard({"max_depth": 3})


def test_file_size_cap_is_enforced_before_the_excess_bytes_are_scanned():
    policy = dataclasses.replace(POLICY, max_file_bytes=10)
    assert code(b'{"a":1}   ', policy=policy) == "ok"  # exactly 10 bytes
    assert outcome(b'{"a":1}    ', policy=policy) == ("file_too_large", 10)
    guard = JsonStreamGuard(policy)
    guard.feed(b'{"a":1}')
    with pytest.raises(JsonGuardError) as err:
        guard.feed(b"NaN!")  # would be trailing_data if it were scanned
    assert err.value.code == "file_too_large"
    # With the whole document in hand the size is checked first, at every chunk size, even
    # when an earlier byte is also invalid.
    oversize_and_broken = b'{"a":NaN}  '
    assert len(oversize_and_broken) == 11
    for chunk in CHUNKINGS:
        assert outcome(oversize_and_broken, chunk, policy) == ("file_too_large", 10)


def test_root_scalar_policy_ends_a_number_only_at_end_of_input():
    relaxed = dataclasses.replace(POLICY, require_root_object=False)
    for data in (b"42", b" -1.5e3 ", b'"x"', b"[1,2]", b"true", b"null", b"{}"):
        for chunk in (1, 2, DEFAULT_CHUNK_BYTES):
            assert code(data, chunk, relaxed) == "ok", data
    assert code(b"1 2", policy=relaxed) == "trailing_data"
    assert code(b"01", policy=relaxed) == "invalid_number"
    assert code(b"1e", policy=relaxed) == "invalid_number"
    assert code(b"-", policy=relaxed) == "invalid_number"
    assert code(b"NaN", policy=relaxed) == "unexpected_byte"
    assert code(b"tru", policy=relaxed) == "truncated_document"
    assert code(b"1e999", policy=relaxed) == "exponent_too_large"
    assert relaxed.policy_sha256 != POLICY.policy_sha256


class _Doc(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    a: int


def test_parser_only_ever_sees_bytes_that_passed_the_guard(monkeypatch):
    assert validate_guarded_model(_Doc, b'{"a": 1}').a == 1
    calls = []
    original = _Doc.model_validate_json
    monkeypatch.setattr(
        _Doc,
        "model_validate_json",
        classmethod(lambda cls, raw: calls.append(raw) or original(raw)),
    )
    loads_calls = []
    monkeypatch.setattr(json, "loads", lambda raw, **kw: loads_calls.append(raw))
    for bad in (
        b'{"a": 1, "\\u0061": 2}',
        b'{"a": NaN}',
        b'{"a": 1} {}',
        b"\xef\xbb\xbf" + b'{"a":1}',
    ):
        with pytest.raises(JsonGuardError):
            validate_guarded_model(_Doc, bad)
        with pytest.raises(JsonGuardError):
            parse_guarded_json(bad)
    assert calls == [] and loads_calls == []
    good = b'{"a": 2}'
    assert validate_guarded_model(_Doc, good).a == 2
    assert calls == [good] and calls[0] is good  # the very same bytes object
