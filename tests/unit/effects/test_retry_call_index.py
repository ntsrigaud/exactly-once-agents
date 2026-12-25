"""The call index across a real retry of LangGraph (ticket 4.3, AC1; ADR 0007, Section 1).

ADR 0007 decides that the call index starts again at 0 in every execution of a node, a retry by
`TOOL_RETRY` in the same worker included, so that the retried call carries the key of the call
that failed. The retry is LangGraph's and the decorator wraps the tool, not the node, so the
decorator has to see the new execution by itself: a retry simulated by resetting the count by
hand would show nothing. Here the graph is compiled, its node has W1's own `TOOL_RETRY`, the
decorated call fails with a connection error, and the test resets nothing.

Each call records what it saw: `get_runtime().execution_info.node_attempt`, the task id, the
four fields of the key the node's config holds, and the key the decorator gave it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, TypedDict

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_config
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import get_runtime

from eoa.effects import Effectful, MemoryIntentStore, Switches, UnknownOutcome
from eoa.effects.key import StepFields, logical_step_key, step_fields
from eoa.services.ledger import Effect, MemoryLedger
from eoa.workloads.w1 import CHARGE_EFFECT, TOOL_RETRY

# Keyed calls without an intent log: what the worker gives the decorator under fix `server`.
KEYED = Switches(intent_log=False, read_back=False, server_dedup=True)
ARGS = {"amount_cents": 1250}


class State(TypedDict, total=False):
    run_id: str
    effect_id: int


@dataclass(frozen=True)
class Seen:
    """What one call of the decorated tool saw."""

    key: str
    node_attempt: int
    task_id: str
    fields: StepFields


class FailingService:
    """A payments stand-in whose first `failures` calls end by a connection error."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.ledger = MemoryLedger(CHARGE_EFFECT)
        self.seen: list[Seen] = []
        self.reads: list[str] = []

    def call(self, run_id: str, args: Mapping[str, Any], key: str) -> Effect:
        info = get_runtime().execution_info
        assert info is not None
        self.seen.append(Seen(key, info.node_attempt, info.task_id, step_fields(get_config())))
        if len(self.seen) <= self.failures:
            raise httpx.ConnectError("connection refused")
        return self.ledger.record(run_id, args, key)

    def read_back(self, run_id: str, key: str) -> list[Effect]:
        """The run's rows of the key: what reconcile asks when read-back is on."""
        self.reads.append(key)
        return self.ledger.effects(run_id, key)


def graph_with_tool_retry(service: FailingService, effectful: Effectful | None = None) -> Any:
    """`START -> charge -> END`, the node with W1's `TOOL_RETRY`, its call decorated."""
    decorate = (effectful or Effectful(KEYED))(CHARGE_EFFECT, service.read_back)
    charge_call = decorate(service.call)

    def charge(state: State) -> State:
        return {"effect_id": charge_call(state["run_id"], ARGS)}

    builder = StateGraph(State)
    builder.add_node("charge", charge, retry_policy=TOOL_RETRY)
    builder.add_edge(START, "charge")
    builder.add_edge("charge", END)
    return builder.compile(checkpointer=InMemorySaver())


@pytest.mark.parametrize("failures", [1, 2])
def test_ac1_a_call_retried_by_tool_retry_has_index_0_and_the_key_of_the_failed_call(
    failures: int,
) -> None:
    run_id = f"ac1-retry-{failures}"
    service = FailingService(failures)
    graph = graph_with_tool_retry(service)
    final = graph.invoke({"run_id": run_id}, {"configurable": {"thread_id": run_id}})
    seen = service.seen
    # LangGraph ran the node again in this process, once per failure, and says so to the tool.
    assert [call.node_attempt for call in seen] == list(range(1, failures + 2))
    # The step, the node, the path and the task are those of the failed call.
    assert {call.fields for call in seen} == {
        StepFields(run_id, 1, "charge", ("__pregel_pull", "charge"))
    }
    assert len({call.task_id for call in seen}) == 1
    # Every execution starts its count again: index 0, so one key, with no reset by the test.
    key = logical_step_key(run_id, 1, "charge", ("__pregel_pull", "charge"), 0)
    assert [call.key for call in seen] == [key] * (failures + 1)
    assert key != logical_step_key(run_id, 1, "charge", ("__pregel_pull", "charge"), 1)
    # The call that got through is the one effect, under that key.
    (effect,) = service.ledger.effects(run_id)
    assert (effect.idempotency_key, final["effect_id"]) == (key, effect.effect_id)


def test_ac1_with_a_store_the_retried_call_meets_the_intent_of_the_failed_call() -> None:
    """The retried call found the row the failed call wrote: it computed that call's key.

    With the intent log on, the failed send leaves its intent `intended`. The retry by
    `TOOL_RETRY` has index 0 again, so the same key, and meets that row; a count that went on
    to 1 would write a second row under another key. What the decorator then does with the
    row is reconcile (ticket 4.4, #146; ADR 0007, Section 3), under the key of the failed
    call: with read-back on it reads back by that key, finds no row, since the failed call
    never reached the service, and sends the call with that key. With neither read-back nor
    server dedup it raises `UnknownOutcome` for that key and makes no call.
    """
    run_id = "ac1-retry-store"
    key = logical_step_key(run_id, 1, "charge", ("__pregel_pull", "charge"), 0)
    thread = {"configurable": {"thread_id": run_id}}
    service = FailingService(failures=1)
    store = MemoryIntentStore()
    logged = Switches(intent_log=True, read_back=True, server_dedup=False)
    graph = graph_with_tool_retry(service, Effectful(logged, store))
    final = graph.invoke({"run_id": run_id}, thread)
    # One row, under the key of index 0: attempt 2 met it, read back by it and sent with it.
    assert [(call.node_attempt, call.key) for call in service.seen] == [(1, key), (2, key)]
    assert service.reads == [key]
    (effect,) = service.ledger.effects(run_id)
    assert (effect.idempotency_key, final["effect_id"]) == (key, effect.effect_id)
    assert [(row.idempotency_key, row.state) for row in store.rows()] == [(key, "committed")]
    # With neither path, attempt 2 meets the row all the same, and makes no call.
    service = FailingService(failures=1)
    store = MemoryIntentStore()
    alone = Switches(intent_log=True, read_back=False, server_dedup=False)
    graph = graph_with_tool_retry(service, Effectful(alone, store))
    with pytest.raises(UnknownOutcome) as caught:
        graph.invoke({"run_id": run_id}, thread)
    assert [(call.node_attempt, call.key) for call in service.seen] == [(1, key)]
    assert [(row.idempotency_key, row.state) for row in store.rows()] == [(key, "intended")]
    assert caught.value.key == key and service.reads == []
    assert service.ledger.effects(run_id) == []


def test_ac1_tool_retry_gives_up_after_its_three_attempts_all_with_one_key() -> None:
    run_id = "ac1-retry-exhausted"
    service = FailingService(failures=3)
    graph = graph_with_tool_retry(service)
    with pytest.raises(httpx.ConnectError):
        graph.invoke({"run_id": run_id}, {"configurable": {"thread_id": run_id}})
    assert [call.node_attempt for call in service.seen] == [1, 2, 3]
    assert len({call.key for call in service.seen}) == 1
    assert service.ledger.effects(run_id) == []
