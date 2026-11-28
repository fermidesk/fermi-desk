"""Bounded streaming JSON pre-parser (docs/V0_3_SPEC.md Section 4.2, stage 5).

The guard inspects raw bytes incrementally, in fixed chunks, before ``json.loads`` or
pydantic ever sees a payload. It never builds a DOM: memory is bounded by the policy
(an open-container stack of at most ``max_depth`` frames, the decoded key names of the
open objects, and one number token). It fails closed on the first violation, in byte
order, with a stable ``JsonGuardError.code``.

Enforced, all on the raw byte stream:

- strict UTF-8 (incremental, flushed at every string boundary); no byte-order mark, no
  UTF-16/32, no raw ``0x00``, no escaped ``\\u0000``;
- no unpaired surrogate escapes; valid pairs are combined before any length or
  duplicate-key check;
- no duplicate keys within one object, compared on the *decoded* key (so ``"a"`` and
  ``"\\u0061"`` collide);
- the RFC 8259 grammar exactly: no ``NaN`` / ``Infinity``, no leading zeros, no ``+1``,
  no trailing decimal point, no trailing commas, no comments;
- numeric bounds checked on the token text before any float conversion (token length and
  explicit exponent), then a finiteness check on the converted value;
- one top-level document, with only whitespace after it.

Only after ``stream_validate_json_bytes`` returns may the same immutable ``bytes`` object
be handed to a parser (``parse_guarded_json`` / ``validate_guarded_model``).
"""

from __future__ import annotations

import codecs
import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, fields
from typing import Any, TypeVar

from pydantic import BaseModel

from fermi_desk.errors import JsonGuardError

DEFAULT_CHUNK_BYTES = 8192


@dataclass(frozen=True)
class JsonGuardPolicy:
    """Immutable limits for one guarded JSON document. Defaults are the audited P0 values."""

    max_file_bytes: int = 4_999_999  # strictly below 5,000,000 bytes
    max_depth: int = 16  # the root container counts as 1
    max_object_members: int = 128  # per object
    max_array_elements: int = 16_384  # per array
    max_value_nodes: int = 100_000  # containers + scalars, whole document
    max_string_utf8_bytes: int = 4_096  # decoded string value, UTF-8 bytes
    max_key_utf8_bytes: int = 128  # decoded object key, UTF-8 bytes
    max_number_token_bytes: int = 64
    max_decimal_exponent: int = 308  # |explicit exponent|
    require_root_object: bool = True

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if f.name == "require_root_object":
                if type(value) is not bool:
                    raise JsonGuardError("invalid_policy", 0, f"{f.name} must be a bool")
                continue
            floor = 0 if f.name == "max_decimal_exponent" else 1
            if type(value) is not int or value < floor:
                raise JsonGuardError("invalid_policy", 0, f"{f.name} must be an int >= {floor}")

    def canonical_bytes(self) -> bytes:
        """Canonical serialisation: sorted keys, no whitespace, ASCII."""
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode("ascii")

    @property
    def policy_sha256(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


P0_JSON_GUARD_POLICY = JsonGuardPolicy()


@dataclass(frozen=True)
class JsonGuardReport:
    """What the guard saw in an accepted document."""

    total_bytes: int
    sha256: str
    value_nodes: int
    max_depth: int
    policy_sha256: str


# ---------------------------------------------------------------- tokenizer states
_S_ROOT = 0  # before the top-level value
_S_VALUE = 1  # a value is required (after ':' or after ',' in an array)
_S_ARRAY_FIRST = 2  # just after '[': a value or ']'
_S_OBJECT_FIRST = 3  # just after '{': a key or '}'
_S_OBJECT_KEY = 4  # after ',' in an object: a key is required
_S_COLON = 5  # after a key: ':' is required
_S_AFTER_VALUE = 6  # after a value inside a container: ',' or the closing bracket
_S_DONE = 7  # the top-level value is complete: whitespace only
_S_STRING = 8  # inside a string, not in an escape
_S_ESCAPE = 9  # just after a backslash
_S_UNICODE = 10  # inside the four hex digits of \uXXXX
_S_LOW_BACKSLASH = 11  # after a high surrogate: the next byte must be a backslash
_S_LOW_U = 12  # after that backslash: the next byte must be 'u'
_S_NUMBER = 13  # inside a number token
_S_LITERAL = 14  # inside true / false / null

_WS_RUN = re.compile(rb"[ \t\n\r]+")
_PLAIN_RUN = re.compile(rb'[^"\\\x00-\x1f]+')
_NUMBER_RUN = re.compile(rb"[-+.0-9eE]+")
_NUMBER_GRAMMAR = re.compile(rb"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE]([+-]?[0-9]+))?")

_SIMPLE_ESCAPES = {
    0x22: b'"',
    0x5C: b"\\",
    0x2F: b"/",
    0x62: b"\b",
    0x66: b"\f",
    0x6E: b"\n",
    0x72: b"\r",
    0x74: b"\t",
}
_LITERALS = {0x74: b"true", 0x66: b"false", 0x6E: b"null"}
_BOM_LEAD_BYTES = (0xEF, 0xFE, 0xFF)  # UTF-8 BOM; UTF-16 BE / LE BOMs


def _hex_value(b: int) -> int:
    if 0x30 <= b <= 0x39:
        return b - 0x30
    if 0x61 <= b <= 0x66:
        return b - 0x57
    if 0x41 <= b <= 0x46:
        return b - 0x37
    return -1


class JsonStreamGuard:
    """Incremental guard: ``feed`` chunks of any size, then ``close``.

    Partial tokens (multi-byte UTF-8 sequences, escapes, surrogate pairs, numbers,
    literals) are carried across chunk boundaries, so the verdict does not depend on how
    the bytes are split. After a violation the guard stays failed.
    """

    def __init__(self, policy: JsonGuardPolicy = P0_JSON_GUARD_POLICY) -> None:
        if not isinstance(policy, JsonGuardPolicy):
            raise JsonGuardError("invalid_policy", 0, "policy must be a JsonGuardPolicy")
        self._policy = policy
        self._state = _S_ROOT
        # One frame per open container: [is_object, n_children, decoded key set | None].
        self._stack: list[list[Any]] = []
        self._total = 0
        self._nodes = 0
        self._max_depth = 0
        self._sha = hashlib.sha256()
        self._decoder = codecs.getincrementaldecoder("utf-8")("strict")
        self._str_is_key = False
        self._str_len = 0
        self._key = bytearray()
        self._hex_acc = 0
        self._hex_n = 0
        self._high: int | None = None
        self._num = bytearray()
        self._lit = b""
        self._lit_pos = 0
        self._finished = False

    # ------------------------------------------------------------------ helpers
    def _fail(self, code: str, offset: int, detail: str = "") -> None:
        self._finished = True
        raise JsonGuardError(code, offset, detail)

    def _value_done(self) -> None:
        self._state = _S_AFTER_VALUE if self._stack else _S_DONE

    def _push(self, is_object: bool, offset: int) -> None:
        if len(self._stack) >= self._policy.max_depth:
            self._fail("too_deep", offset, f"nesting exceeds max_depth={self._policy.max_depth}")
        self._stack.append([is_object, 0, set() if is_object else None])
        self._max_depth = max(self._max_depth, len(self._stack))

    def _close_container(self) -> None:
        self._stack.pop()
        self._value_done()

    def _begin_value(self, b: int, offset: int) -> None:
        policy = self._policy
        self._nodes += 1
        if self._nodes > policy.max_value_nodes:
            self._fail(
                "too_many_values", offset, f"more than max_value_nodes={policy.max_value_nodes}"
            )
        if self._stack and not self._stack[-1][0]:
            frame = self._stack[-1]
            frame[1] += 1
            if frame[1] > policy.max_array_elements:
                self._fail(
                    "array_too_long",
                    offset,
                    f"more than max_array_elements={policy.max_array_elements}",
                )
        if b == 0x7B:  # {
            self._push(True, offset)
            self._state = _S_OBJECT_FIRST
        elif b == 0x5B:  # [
            self._push(False, offset)
            self._state = _S_ARRAY_FIRST
        elif b == 0x22:  # "
            self._str_is_key = False
            self._str_len = 0
            self._state = _S_STRING
        elif b == 0x2D or 0x30 <= b <= 0x39:  # - or digit
            self._num = bytearray((b,))
            self._state = _S_NUMBER
        elif b in _LITERALS:
            self._lit = _LITERALS[b]
            self._lit_pos = 1
            self._state = _S_LITERAL
        else:
            self._fail("unexpected_byte", offset, f"byte 0x{b:02x} cannot start a JSON value")

    def _begin_key(self, offset: int) -> None:
        frame = self._stack[-1]
        frame[1] += 1
        if frame[1] > self._policy.max_object_members:
            self._fail(
                "too_many_members",
                offset,
                f"more than max_object_members={self._policy.max_object_members}",
            )
        self._str_is_key = True
        self._str_len = 0
        self._key = bytearray()
        self._state = _S_STRING

    def _account_string_bytes(self, n: int, offset: int, raw_run: bool) -> None:
        """Add ``n`` decoded UTF-8 bytes to the open string and enforce its cap.

        The reported offset is chunk-independent: for a raw run it is the first byte past
        the cap, for an escape it is the last byte of the escape sequence.
        """
        policy = self._policy
        cap = policy.max_key_utf8_bytes if self._str_is_key else policy.max_string_utf8_bytes
        room = cap - self._str_len
        self._str_len += n
        if n > room:
            where = offset + room if raw_run else offset
            if self._str_is_key:
                self._fail("key_too_long", where, f"key exceeds max_key_utf8_bytes={cap}")
            self._fail("string_too_long", where, f"string exceeds max_string_utf8_bytes={cap}")

    def _raw_string_run(self, run: bytes, offset: int) -> None:
        # Decode first, so that malformed UTF-8 is reported at its own position even when
        # the same run would also exceed the length cap further on.
        pending = len(self._decoder.getstate()[0])
        try:
            self._decoder.decode(run)
        except UnicodeDecodeError as exc:
            self._fail("invalid_utf8", offset - pending + exc.start, exc.reason)
        self._account_string_bytes(len(run), offset, True)
        if self._str_is_key:
            self._key += run

    def _flush_utf8(self, offset: int) -> None:
        try:
            self._decoder.decode(b"", True)
        except UnicodeDecodeError as exc:
            self._fail("invalid_utf8", offset, exc.reason)
        self._decoder.reset()

    def _decoded_escape(self, encoded: bytes, offset: int) -> None:
        self._account_string_bytes(len(encoded), offset, False)
        if self._str_is_key:
            self._key += encoded
        self._state = _S_STRING

    def _end_string(self, offset: int) -> None:
        if not self._str_is_key:
            self._value_done()
            return
        key = bytes(self._key)
        seen = self._stack[-1][2]
        if key in seen:
            self._fail("duplicate_key", offset, "an object repeats a decoded key name")
        seen.add(key)
        self._state = _S_COLON

    def _code_unit(self, unit: int, offset: int) -> None:
        high = self._high
        if high is None:
            if 0xD800 <= unit <= 0xDBFF:
                self._high = unit
                self._state = _S_LOW_BACKSLASH
                return
            if 0xDC00 <= unit <= 0xDFFF:
                self._fail("unpaired_surrogate", offset, "low surrogate escape without a high one")
            if unit == 0:
                self._fail("escaped_nul", offset, "\\u0000 is not allowed")
            code_point = unit
        else:
            if not 0xDC00 <= unit <= 0xDFFF:
                self._fail("unpaired_surrogate", offset, "high surrogate escape without a low one")
            code_point = 0x10000 + ((high - 0xD800) << 10) + (unit - 0xDC00)
            self._high = None
        self._decoded_escape(chr(code_point).encode("utf-8"), offset)

    def _end_number(self, offset: int) -> None:
        token = bytes(self._num)
        match = _NUMBER_GRAMMAR.fullmatch(token)
        if match is None:
            self._fail("invalid_number", offset, "token is not an RFC 8259 number")
        exponent = match.group(1)
        if exponent is not None and abs(int(exponent)) > self._policy.max_decimal_exponent:
            self._fail(
                "exponent_too_large",
                offset,
                f"|exponent| exceeds max_decimal_exponent={self._policy.max_decimal_exponent}",
            )
        if not math.isfinite(float(token.decode("ascii"))):
            self._fail("number_overflow", offset, "number is not a finite IEEE-754 double")
        self._num = bytearray()
        self._value_done()

    def _structural(self, state: int, b: int, offset: int) -> None:
        if state == _S_DONE:
            self._fail("trailing_data", offset, "non-whitespace bytes after the document")
        elif state == _S_ROOT:
            if self._policy.require_root_object and b != 0x7B:
                self._fail("root_not_object", offset, "the top-level value must be an object")
            self._begin_value(b, offset)
        elif state == _S_VALUE:
            self._begin_value(b, offset)
        elif state == _S_ARRAY_FIRST:
            if b == 0x5D:  # ]
                self._close_container()
            else:
                self._begin_value(b, offset)
        elif state in (_S_OBJECT_FIRST, _S_OBJECT_KEY):
            if b == 0x22:
                self._begin_key(offset)
            elif b == 0x7D and state == _S_OBJECT_FIRST:  # }
                self._close_container()
            else:
                self._fail("unexpected_byte", offset, "expected an object key")
        elif state == _S_COLON:
            if b != 0x3A:
                self._fail("unexpected_byte", offset, "expected ':' after an object key")
            self._state = _S_VALUE
        else:  # _S_AFTER_VALUE
            is_object = self._stack[-1][0]
            if b == 0x2C:  # ,
                self._state = _S_OBJECT_KEY if is_object else _S_VALUE
            elif (b == 0x7D and is_object) or (b == 0x5D and not is_object):
                self._close_container()
            else:
                self._fail("unexpected_byte", offset, "expected ',' or a closing bracket")

    # --------------------------------------------------------------------- API
    def feed(self, chunk: bytes | bytearray | memoryview) -> None:
        """Consume the next chunk of the document (any length, including 1 byte)."""
        if self._finished:
            raise JsonGuardError("guard_finished", self._total, "guard already closed or failed")
        if not isinstance(chunk, bytes | bytearray | memoryview):
            self._fail("invalid_input_type", self._total, "chunks must be bytes-like")
        data = bytes(chunk)
        n = len(data)
        base = self._total
        policy = self._policy
        if base + n > policy.max_file_bytes:
            self._fail(
                "file_too_large",
                policy.max_file_bytes,
                f"document exceeds max_file_bytes={policy.max_file_bytes}",
            )
        self._total = base + n
        self._sha.update(data)
        i = 0
        while i < n:
            state = self._state
            if state == _S_STRING:
                run = _PLAIN_RUN.match(data, i)
                if run is not None:
                    end = run.end()
                    self._raw_string_run(data[i:end], base + i)
                    i = end
                    continue
                b = data[i]
                if b == 0x22:
                    self._flush_utf8(base + i)
                    self._end_string(base + i)
                elif b == 0x5C:
                    self._flush_utf8(base + i)
                    self._state = _S_ESCAPE
                elif b == 0x00:
                    self._fail("raw_nul", base + i, "raw 0x00 byte")
                else:
                    self._fail("control_character", base + i, f"raw 0x{b:02x} inside a string")
                i += 1
                continue
            if state == _S_NUMBER:
                run = _NUMBER_RUN.match(data, i)
                if run is None:
                    self._end_number(base + i)  # the terminating byte is re-read below
                    continue
                end = run.end()
                room = policy.max_number_token_bytes - len(self._num)
                if end - i > room:
                    self._fail(
                        "number_too_long",
                        base + i + room,
                        f"number exceeds max_number_token_bytes={policy.max_number_token_bytes}",
                    )
                self._num += data[i:end]
                i = end
                continue
            b = data[i]
            offset = base + i
            if b == 0x00:
                self._fail("raw_nul", offset, "raw 0x00 byte")
            if state == _S_ESCAPE:
                simple = _SIMPLE_ESCAPES.get(b)
                if simple is not None:
                    self._decoded_escape(simple, offset)
                elif b == 0x75:  # u
                    self._hex_acc = 0
                    self._hex_n = 0
                    self._state = _S_UNICODE
                else:
                    self._fail("invalid_escape", offset, f"unknown escape 0x{b:02x}")
            elif state == _S_UNICODE:
                digit = _hex_value(b)
                if digit < 0:
                    self._fail("invalid_escape", offset, "\\u needs four hex digits")
                self._hex_acc = self._hex_acc * 16 + digit
                self._hex_n += 1
                if self._hex_n == 4:
                    self._code_unit(self._hex_acc, offset)
            elif state == _S_LOW_BACKSLASH:
                if b != 0x5C:
                    self._fail("unpaired_surrogate", offset, "high surrogate escape alone")
                self._state = _S_LOW_U
            elif state == _S_LOW_U:
                if b != 0x75:
                    self._fail("unpaired_surrogate", offset, "high surrogate escape alone")
                self._hex_acc = 0
                self._hex_n = 0
                self._state = _S_UNICODE
            elif state == _S_LITERAL:
                if b != self._lit[self._lit_pos]:
                    self._fail("invalid_literal", offset, "expected true, false or null")
                self._lit_pos += 1
                if self._lit_pos == len(self._lit):
                    self._value_done()
            elif b in (0x20, 0x0A, 0x0D, 0x09):
                i = _WS_RUN.match(data, i).end()
                continue
            elif b >= 0x80:
                if offset == 0 and b in _BOM_LEAD_BYTES:
                    self._fail("byte_order_mark", offset, "byte-order marks are not allowed")
                self._fail("non_ascii_outside_string", offset, f"byte 0x{b:02x} outside a string")
            else:
                self._structural(state, b, offset)
            i += 1

    def close(self) -> JsonGuardReport:
        """Declare end of input. Raises unless exactly one complete document was seen."""
        if self._finished:
            raise JsonGuardError("guard_finished", self._total, "guard already closed or failed")
        if self._state == _S_NUMBER:  # a top-level number is ended only by end of input
            self._end_number(self._total)
        if self._state == _S_ROOT:
            self._fail("empty_document", self._total, "no JSON value found")
        if self._state != _S_DONE:
            self._fail("truncated_document", self._total, "input ended inside the document")
        self._finished = True
        return JsonGuardReport(
            total_bytes=self._total,
            sha256=self._sha.hexdigest(),
            value_nodes=self._nodes,
            max_depth=self._max_depth,
            policy_sha256=self._policy.policy_sha256,
        )


def stream_validate_json_bytes(
    data: bytes,
    policy: JsonGuardPolicy = P0_JSON_GUARD_POLICY,
    *,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
) -> JsonGuardReport:
    """Run the guard over ``data`` in ``chunk_bytes`` pieces; raise ``JsonGuardError`` or pass.

    ``data`` must be an immutable ``bytes`` object, so that the bytes a parser sees later
    are exactly the bytes that were inspected here.
    """
    if type(data) is not bytes:
        raise JsonGuardError("invalid_input_type", 0, "data must be an immutable bytes object")
    if type(chunk_bytes) is not int or chunk_bytes < 1:
        raise JsonGuardError("invalid_policy", 0, "chunk_bytes must be an int >= 1")
    guard = JsonStreamGuard(policy)
    if len(data) > policy.max_file_bytes:
        # Known up front here, so an oversize document is refused before any of it is
        # scanned and the verdict does not depend on the chunk size.
        raise JsonGuardError(
            "file_too_large",
            policy.max_file_bytes,
            f"document exceeds max_file_bytes={policy.max_file_bytes}",
        )
    view = memoryview(data)
    for start in range(0, len(data), chunk_bytes):
        guard.feed(view[start : start + chunk_bytes])
    return guard.close()


def parse_guarded_json(data: bytes, policy: JsonGuardPolicy = P0_JSON_GUARD_POLICY) -> Any:
    """Guard ``data``, then parse those same bytes with the standard library."""
    stream_validate_json_bytes(data, policy)
    return json.loads(data)


_ModelT = TypeVar("_ModelT", bound=BaseModel)


def validate_guarded_model(
    model: type[_ModelT], data: bytes, policy: JsonGuardPolicy = P0_JSON_GUARD_POLICY
) -> _ModelT:
    """Guard ``data``, then validate those same bytes against a strict pydantic model."""
    stream_validate_json_bytes(data, policy)
    return model.model_validate_json(data)
