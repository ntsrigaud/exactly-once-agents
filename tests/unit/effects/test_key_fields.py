"""The reader of the logical-step key's fields from a LangGraph config (ticket 4.1, AC2).

ADR 0002 names the four places a node's config holds the key's fields, and what the key never
reads. The configs here have the shape fact N0 of that ADR records for node `a`; no LangGraph
is needed to read one, and `tests/integration/test_key_resume.py` reads the real one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from eoa.effects.key import (
    PLACES,
    MissingKeyFieldError,
    StepFields,
    key_from_config,
    logical_step_key,
    place,
    step_fields,
)

ADR_0002 = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "adr"
    / "0002-logical-step-key-and-langgraph-facts.md"
)

# The four places of ADR 0002's Decision table, as the reader names them.
ADR_PLACES = {
    "thread_id": 'config["configurable"]["thread_id"]',
    "step": 'config["metadata"]["langgraph_step"]',
    "node": 'config["metadata"]["langgraph_node"]',
    "task_path": 'config["metadata"]["langgraph_path"]',
}


def node_config(**changes: Any) -> dict[str, Any]:
    """A config as node `a` sees it (ADR 0002, N0); `changes` replace the ids and the rest."""
    task_id = changes.get("task_id", "0b6b4a52-task")
    checkpoint_id = changes.get("checkpoint_id", "1f0c-checkpoint")
    return {
        "tags": changes.get("tags", []),
        "run_id": changes.get("run_id"),
        "recursion_limit": changes.get("recursion_limit", 25),
        "configurable": {
            "thread_id": "thread-1",
            "checkpoint_ns": f"a:{task_id}",
            "checkpoint_id": None,
            "checkpoint_map": {"": checkpoint_id},
            "__pregel_task_id": task_id,
            "node_attempt": changes.get("node_attempt", 1),
        },
        "metadata": {
            "langgraph_step": 1,
            "langgraph_node": "a",
            "langgraph_path": ("__pregel_pull", "a"),
            "langgraph_triggers": changes.get("triggers", ("branch:to:a",)),
            "langgraph_checkpoint_ns": f"a:{task_id}",
            "node_attempt": changes.get("node_attempt", 1),
        },
    }


class Recorded(Mapping[str, Any]):
    """A mapping that records each key read from it, and from the mappings it holds."""

    def __init__(self, held: Mapping[str, Any], reads: list[str], prefix: str = "") -> None:
        self.held = held
        self.reads = reads
        self.prefix = prefix

    def __getitem__(self, key: str) -> Any:
        value = self.held[key]
        if isinstance(value, Mapping):
            return Recorded(value, self.reads, f"{self.prefix}{key}.")
        self.reads.append(f"{self.prefix}{key}")
        return value

    def __iter__(self) -> Iterator[str]:
        raise AssertionError("the reader walks no config: it reads the four places by name")

    def __len__(self) -> int:
        return len(self.held)


def test_ac2_the_fields_come_from_the_four_places_adr_0002_names() -> None:
    assert step_fields(node_config()) == StepFields(
        thread_id="thread-1", step=1, node="a", task_path=("__pregel_pull", "a")
    )
    assert {field: place(field) for field in PLACES} == ADR_PLACES
    decision = ADR_0002.read_text(encoding="utf-8").split("## Decision")[1]
    table = decision.split("The key never reads")[0]
    for where in ADR_PLACES.values():
        assert f"`{where}`" in table, where


def test_ac2_the_key_of_a_config_is_the_key_of_its_fields_and_the_call_index() -> None:
    assert key_from_config(node_config(), 0) == logical_step_key(
        "thread-1", 1, "a", ("__pregel_pull", "a"), 0
    )
    assert key_from_config(node_config(), 1) == logical_step_key(
        "thread-1", 1, "a", ("__pregel_pull", "a"), 1
    )
    assert key_from_config(node_config(), 0) != key_from_config(node_config(), 1)


@pytest.mark.parametrize("field", sorted(ADR_PLACES))
def test_ac2_a_config_that_lacks_a_field_fails_naming_its_place(field: str) -> None:
    section, key = PLACES[field]
    config = node_config()
    del config[section][key]
    with pytest.raises(MissingKeyFieldError) as raised:
        step_fields(config)
    assert ADR_PLACES[field] in str(raised.value)
    with pytest.raises(MissingKeyFieldError) as raised:
        key_from_config(config, 0)
    assert ADR_PLACES[field] in str(raised.value)


@pytest.mark.parametrize(
    ("section", "field"), [("configurable", "thread_id"), ("metadata", "step")]
)
@pytest.mark.parametrize("held", ["absent", None])
def test_ac2_a_config_without_a_whole_section_fails_naming_the_first_place_in_it(
    section: str, field: str, held: str | None
) -> None:
    config = node_config()
    if held == "absent":
        del config[section]
    else:
        config[section] = None
    with pytest.raises(MissingKeyFieldError) as raised:
        step_fields(config)
    assert ADR_PLACES[field] in str(raised.value)


def test_ac2_a_missing_field_is_a_lookup_error() -> None:
    assert issubclass(MissingKeyFieldError, LookupError)


def test_ac2_a_config_whose_every_other_field_differs_gives_the_same_key() -> None:
    """The task id, the checkpoint id, `checkpoint_map`, `checkpoint_ns`, `node_attempt` and
    `run_id` all differ, as after a resume under `async` (ADR 0002, N1): the key does not."""
    first = node_config()
    other = node_config(
        task_id="9d1e77c0-other-task",
        checkpoint_id="1f0d-other-checkpoint",
        node_attempt=2,
        run_id="019b-run",
        tags=["resumed"],
        recursion_limit=50,
        triggers=("branch:to:a", "resume"),
    )
    other["configurable"]["checkpoint_id"] = "1f0d-other-checkpoint"
    other["configurable"]["extra"] = "added"
    other["metadata"]["extra"] = "added"
    for name in ("tags", "run_id", "recursion_limit"):
        assert first[name] != other[name], name
    for section in ("configurable", "metadata"):
        for key in first[section]:
            if (section, key) not in PLACES.values():
                assert first[section][key] != other[section][key], key
    assert step_fields(first) == step_fields(other)
    assert key_from_config(first, 0) == key_from_config(other, 0)


def test_ac2_the_reader_reads_the_four_places_and_nothing_else() -> None:
    reads: list[str] = []
    key_from_config(Recorded(node_config(run_id="019b-run"), reads), 0)
    assert sorted(set(reads)) == [
        "configurable.thread_id",
        "metadata.langgraph_node",
        "metadata.langgraph_path",
        "metadata.langgraph_step",
    ]


def test_ac2_a_path_read_as_a_list_is_the_same_path() -> None:
    """A path that went through JSON is a list: one logical step, one key."""
    config = node_config()
    config["metadata"]["langgraph_path"] = ["__pregel_pull", "a"]
    assert step_fields(config) == step_fields(node_config())
    assert key_from_config(config, 0) == key_from_config(node_config(), 0)


@pytest.mark.parametrize(
    ("field", "value", "named"),
    [
        ("thread_id", None, "NoneType"),
        ("thread_id", 7, "int"),
        ("step", "1", "str"),
        ("step", True, "bool"),
        ("node", None, "NoneType"),
        ("task_path", "__pregel_pull", "str"),
        ("task_path", ("__pregel_pull", 1.5), "float"),
        ("task_path", ("__pregel_pull", (b"a",)), "bytes"),
    ],
)
def test_ac2_a_field_of_another_type_fails_naming_its_place_and_the_type(
    field: str, value: object, named: str
) -> None:
    section, key = PLACES[field]
    config = node_config()
    config[section][key] = value
    with pytest.raises(TypeError) as raised:
        step_fields(config)
    assert ADR_PLACES[field] in str(raised.value)
    assert named in str(raised.value)


@pytest.mark.parametrize("call_index", [None, "0", True, 0.0])
def test_a_call_index_that_is_no_int_fails_naming_it(call_index: Any) -> None:
    with pytest.raises(TypeError, match="call_index"):
        key_from_config(node_config(), call_index)


def test_a_negative_call_index_fails_naming_it() -> None:
    """The decorator counts 0, 1, ... in call order (ADR 0002)."""
    with pytest.raises(ValueError, match="call_index"):
        key_from_config(node_config(), -1)


def sized(tag: bytes, data: bytes) -> bytes:
    return tag + len(data).to_bytes(8, "big") + data


def test_the_key_of_adr_0002s_example_is_pinned() -> None:
    """A stored key must still match after an upgrade: the encoding and the digest are a format.

    The bytes are written out by hand here, apart from the module: `s`, `i` and `t` tag a text,
    an integer in decimal and a path, each followed by a size on 8 bytes, big-endian.
    """
    encoded = b"".join(
        [
            sized(b"s", b"thread-1"),
            sized(b"i", b"1"),
            sized(b"s", b"a"),
            b"t" + (2).to_bytes(8, "big") + sized(b"s", b"__pregel_pull") + sized(b"s", b"a"),
            sized(b"i", b"0"),
        ]
    )
    key = logical_step_key("thread-1", 1, "a", ("__pregel_pull", "a"), 0)
    assert key == hashlib.blake2b(encoded, digest_size=16).hexdigest()
    assert len(key) == 32
