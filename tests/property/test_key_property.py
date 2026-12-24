"""Properties of the logical-step key as a pure function (ticket 4.1, AC1 and AC5).

The key is a BLAKE2b digest over an encoding of the five fields ADR 0002 names: the thread id,
the step, the node, the task path and the call index. No Postgres and no LangGraph here
(`docs/testing.md`): `tests/unit/effects/test_key_fields.py` covers the reader of a config, and
`tests/integration/test_key_resume.py` the key across a real crash and resume.

The encoding is shown to be one-to-one by decoding it: `decode` below reads the bytes back with
no knowledge of the fields, so two field tuples with the same bytes would decode to one tuple.
Values are compared by their `repr`, which tells `True` from `1` where `==` does not.
"""

from __future__ import annotations

import hashlib
import inspect
import itertools
from typing import Any

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from eoa.effects.key import DIGEST_SIZE, encode_fields, logical_step_key

FIELD_NAMES = ("thread_id", "step", "node", "task_path", "call_index")

# A path part is a text, an integer, a boolean or a nested path (a `Send` task's path carries an
# index and its parent's path).
PARTS = st.recursive(
    st.one_of(st.text(), st.integers(), st.booleans()),
    lambda parts: st.lists(parts, max_size=3).map(tuple),
    max_leaves=6,
)
PATHS = st.lists(PARTS, max_size=4).map(tuple)
FIELDS = st.tuples(st.text(), st.integers(), st.text(), PATHS, st.integers(min_value=0))


def take(data: bytes) -> tuple[Any, bytes]:
    """The first value `data` encodes, and the bytes after it."""
    tag, body = data[:1], data[1:]
    if tag == b"b":
        assert body[:1] in (b"\x00", b"\x01"), body[:1]
        return body[:1] == b"\x01", body[1:]
    size, body = int.from_bytes(body[:8], "big"), body[8:]
    if tag == b"s":
        assert len(body) >= size
        return body[:size].decode("utf-8", "surrogatepass"), body[size:]
    if tag == b"i":
        assert len(body) >= size
        return int(body[:size].decode("ascii")), body[size:]
    assert tag == b"t", tag
    parts = []
    for _ in range(size):
        part, body = take(body)
        parts.append(part)
    return tuple(parts), body


def decode(data: bytes) -> tuple[Any, ...]:
    """The five fields `data` encodes; it fails on bytes left over."""
    values = []
    for _ in FIELD_NAMES:
        value, data = take(data)
        values.append(value)
    assert data == b"", data
    return tuple(values)


# --- AC1 ------------------------------------------------------------------------------------


def test_ac1_the_key_takes_the_five_fields_of_adr_0002_and_no_other_input() -> None:
    for function in (logical_step_key, encode_fields):
        parameters = inspect.signature(function).parameters
        assert tuple(parameters) == FIELD_NAMES, function.__name__
        for parameter in parameters.values():
            assert parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD, parameter
            assert parameter.default is inspect.Parameter.empty, parameter


@given(FIELDS)
def test_ac1_the_key_is_the_blake2b_digest_of_the_encoded_fields(fields: tuple[Any, ...]) -> None:
    key = logical_step_key(*fields)
    assert key == hashlib.blake2b(encode_fields(*fields), digest_size=DIGEST_SIZE).hexdigest()
    assert len(key) == 2 * DIGEST_SIZE
    assert key == logical_step_key(*fields)


@given(FIELDS)
def test_ac1_the_encoding_decodes_back_to_the_fields(fields: tuple[Any, ...]) -> None:
    """Decoding gives the fields back, so no two different tuples share their bytes."""
    assert repr(decode(encode_fields(*fields))) == repr(fields)


@given(FIELDS, FIELDS)
def test_ac1_two_different_field_tuples_give_different_bytes_and_keys(
    first: tuple[Any, ...], second: tuple[Any, ...]
) -> None:
    assume(repr(first) != repr(second))
    assert encode_fields(*first) != encode_fields(*second)
    assert logical_step_key(*first) != logical_step_key(*second)


@given(FIELDS, FIELDS)
def test_ac1_changing_any_one_field_changes_the_key(
    fields: tuple[Any, ...], other: tuple[Any, ...]
) -> None:
    key = logical_step_key(*fields)
    changed_fields = 0
    for position, name in enumerate(FIELD_NAMES):
        if repr(other[position]) == repr(fields[position]):
            continue
        changed = (*fields[:position], other[position], *fields[position + 1 :])
        assert logical_step_key(*changed) != key, name
        changed_fields += 1
    assume(changed_fields)


# A separator inside a field cannot stand for a field boundary: each pair below is one text cut
# at two places, or a value moved from one field into its neighbour.
BOUNDARY_PAIRS = [
    (("a|b", 1, "c", (), 0), ("a", 1, "b|c", (), 0)),
    (("ab", 1, "c", (), 0), ("a", 1, "bc", (), 0)),
    (("t1", 1, "n", (), 0), ("t", 11, "n", (), 0)),
    (("t", 1, "2n", (), 0), ("t", 12, "n", (), 0)),
    (("t", 1, "n", ("a", "b"), 0), ("t", 1, "n", ("a,b",), 0)),
    (("t", 1, "n", ("a", "b"), 0), ("t", 1, "n", ("ab",), 0)),
    (("t", 1, "n", ("a", "b"), 0), ("t", 1, "n", (("a", "b"),), 0)),
    (("t", 1, "n", (("a",), "b"), 0), ("t", 1, "n", ("a", ("b",)), 0)),
    (("t", 1, "n", ("a", 1), 0), ("t", 1, "n", ("a",), 10)),
    (("t", 1, "n", ("a", 1), 0), ("t", 1, "n", ("a", "1"), 0)),
    (("t", 1, "n", ("a", 1), 0), ("t", 1, "n", ("a", True), 0)),
    (("t", 1, "n", ("a", 0), 0), ("t", 1, "n", ("a", False), 0)),
    (("t", 1, "n", ("a",), 0), ("t", 1, "na", (), 0)),
    (("t", 1, "n", (), 0), ("t", 1, "n", ((),), 0)),
    (("t", 1, "n", ("",), 0), ("t", 1, "n", (), 0)),
    (("t", -1, "n", (), 1), ("t", 1, "n", (), 1)),
    (("t", 1, "n", (), 10), ("t", 1, "n", (), 1)),
    (("t\x00", 1, "n", (), 0), ("t", 1, "\x00n", (), 0)),
    (("", 1, "tn", (), 0), ("tn", 1, "", (), 0)),
]


@pytest.mark.parametrize(("first", "second"), BOUNDARY_PAIRS)
def test_ac1_a_separator_inside_a_field_is_no_field_boundary(
    first: tuple[Any, ...], second: tuple[Any, ...]
) -> None:
    assert encode_fields(*first) != encode_fields(*second)
    assert logical_step_key(*first) != logical_step_key(*second)
    assert repr(decode(encode_fields(*first))) == repr(first)
    assert repr(decode(encode_fields(*second))) == repr(second)


# --- AC5 ------------------------------------------------------------------------------------

# Ten values of each of the first four fields, close to one another and full of separators, and
# a hundred call indexes: 10 * 10 * 10 * 10 * 100 field tuples, each one distinct.
THREADS = ["", "t", "t|", "t|1", "thread-1", "thread-11", "run:1", "run", "run ", "\u00e9"]
STEPS = list(range(-1, 9))
NODES = ["", "a", "b", "a|", "|a", "charge", "notify", "a:1", "1", "a\x00"]
TASK_PATHS: list[tuple[Any, ...]] = [
    (),
    ("__pregel_pull",),
    ("__pregel_pull", "a"),
    ("__pregel_pull", "b"),
    ("__pregel_pull,a",),
    ("__pregel_pull", "a", 0),
    ("__pregel_push", 0),
    ("__pregel_push", 1),
    ("__pregel_push", 0, True),
    ("__pregel_push", ("__pregel_pull", "a"), 0),
]
CALL_INDEXES = list(range(100))
MILLION = 10**6


def test_ac5_a_million_distinct_field_tuples_give_a_million_keys() -> None:
    values = (THREADS, STEPS, NODES, TASK_PATHS, CALL_INDEXES)
    for field in values:
        assert len({repr(value) for value in field}) == len(field), field
    assert [len(field) for field in values] == [10, 10, 10, 10, 100]
    keys = {logical_step_key(*fields) for fields in itertools.product(*values)}
    assert len(keys) == MILLION
