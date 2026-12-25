"""The logical-step idempotency key (ticket 4.1, ADR 0002).

A key names one effect of one logical step: `blake2b(thread_id, step, node, task_path,
call_index)`. Its five fields keep their value when a crashed run resumes (ADR 0002, N1 to N3),
so a re-executed tool call carries the key of the first one. Four of them are read from the
config a node sees, from the four places the ADR names and from nothing else; the fifth, the
call index, is counted by the caller per node execution (0, 1, ... in call order).

The key never reads the task id, the checkpoint id, `checkpoint_map`, `checkpoint_ns`,
`node_attempt` or `run_id`: the first four change on resume under `async` when the checkpoint
a super-step started from was not durable, and the last two say nothing of the step.

The encoding is a format: a key stored by one version must equal the key another computes for
the same step. Each value is written with a one-byte tag and, but for a boolean, its size on
8 bytes, big-endian, so every value says where it ends and no content can stand for a boundary:

- `s`, the size, the text in UTF-8;
- `i`, the size, the integer in decimal ASCII;
- `b`, then one byte, 1 or 0, for a boolean (in a path only);
- `t`, the count of parts, then each part, for a path or a path nested in one.

The five fields follow one another in the order above. Two different field tuples therefore
never give the same bytes, and the key is the BLAKE2b digest of those bytes, on `DIGEST_SIZE`
bytes, in hexadecimal. A path given as a list is the path given as a tuple.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

# The digest's size in bytes: 128 bits, so the key is 32 hexadecimal digits. Among 10^12 keys
# the chance of any collision is under 10^-14.
DIGEST_SIZE = 16

# A part of a task path, once checked: `("__pregel_pull", "a")` for a node, and for a `Send`
# task an index and the parent's path. `bool` is an `int` to the type checker.
type PathPart = str | int | tuple[PathPart, ...]

# Where each field a config holds is read: the section of the config, then the key in it
# (ADR 0002, Decision).
PLACES: Mapping[str, tuple[str, str]] = {
    "thread_id": ("configurable", "thread_id"),
    "step": ("metadata", "langgraph_step"),
    "node": ("metadata", "langgraph_node"),
    "task_path": ("metadata", "langgraph_path"),
}


class StepFields(NamedTuple):
    """The four key fields a node's config holds; the call index is the fifth."""

    thread_id: str
    step: int
    node: str
    task_path: tuple[PathPart, ...]


class MissingKeyFieldError(LookupError):
    """A config lacks a field of the key; the message names the place it is read from."""


def place(field: str) -> str:
    """The place `field` is read from, as ADR 0002 writes it."""
    section, key = PLACES[field]
    return f'config["{section}"]["{key}"]'


# --- checks: a value of another type fails, naming the field ----------------------------------


def _text(name: str, value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str, not {type(value).__name__}")
    return value


def _integer(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, not {type(value).__name__}")
    return value


def _path(name: str, value: object) -> tuple[PathPart, ...]:
    if not isinstance(value, tuple | list):
        raise TypeError(f"{name} must be a tuple or a list, not {type(value).__name__}")
    return tuple(_part(name, part) for part in value)


def _part(name: str, part: object) -> PathPart:
    if isinstance(part, str | int):
        return part
    if isinstance(part, tuple | list):
        return _path(name, part)
    raise TypeError(
        f"{name} holds a {type(part).__name__}: a path is made of str, int, bool and paths"
    )


# --- encoding ---------------------------------------------------------------------------------


def _sized(tag: bytes, data: bytes) -> bytes:
    return tag + len(data).to_bytes(8, "big") + data


def _encode_text(value: str) -> bytes:
    return _sized(b"s", value.encode("utf-8", "surrogatepass"))


def _encode_integer(value: int) -> bytes:
    return _sized(b"i", str(value).encode("ascii"))


def _encode_path(path: Sequence[PathPart]) -> bytes:
    encoded = [b"t", len(path).to_bytes(8, "big")]
    for part in path:
        if isinstance(part, str):
            encoded.append(_encode_text(part))
        elif isinstance(part, bool):
            encoded.append(b"b\x01" if part else b"b\x00")
        elif isinstance(part, int):
            encoded.append(_encode_integer(part))
        else:
            encoded.append(_encode_path(part))
    return b"".join(encoded)


def encode_fields(
    thread_id: str, step: int, node: str, task_path: Sequence[object], call_index: int
) -> bytes:
    """The bytes the key is the digest of: the five fields, each one self-delimited."""
    index = _integer("call_index", call_index)
    if index < 0:
        raise ValueError(f"call_index must be 0 or more, not {index}")
    return b"".join(
        (
            _encode_text(_text("thread_id", thread_id)),
            _encode_integer(_integer("step", step)),
            _encode_text(_text("node", node)),
            _encode_path(_path("task_path", task_path)),
            _encode_integer(index),
        )
    )


def logical_step_key(
    thread_id: str, step: int, node: str, task_path: Sequence[object], call_index: int
) -> str:
    """The idempotency key of call `call_index` of one logical step: 32 hexadecimal digits."""
    encoded = encode_fields(thread_id, step, node, task_path, call_index)
    return hashlib.blake2b(encoded, digest_size=DIGEST_SIZE).hexdigest()


# --- the reader of a node's config ------------------------------------------------------------


def _read(config: Mapping[str, Any], field: str) -> object:
    section, key = PLACES[field]
    held = config.get(section)
    if not isinstance(held, Mapping) or key not in held:
        raise MissingKeyFieldError(
            f"the config lacks {place(field)}, the {field} of the logical-step key (ADR 0002)"
        )
    value: object = held[key]
    return value


def step_fields(config: Mapping[str, Any]) -> StepFields:
    """The four fields of the key that `config` holds, a config as a LangGraph node sees it.

    Raises `MissingKeyFieldError` naming the place of a field the config lacks, and
    `TypeError` naming it when the value there has another type.
    """
    return StepFields(
        thread_id=_text(place("thread_id"), _read(config, "thread_id")),
        step=_integer(place("step"), _read(config, "step")),
        node=_text(place("node"), _read(config, "node")),
        task_path=_path(place("task_path"), _read(config, "task_path")),
    )


def key_from_config(config: Mapping[str, Any], call_index: int) -> str:
    """The key of call `call_index` of the node execution whose config is `config`."""
    fields = step_fields(config)
    return logical_step_key(
        fields.thread_id, fields.step, fields.node, fields.task_path, call_index
    )
