"""The intent log and the effectful decorator, on an in-memory store (ticket 4.3; ADR 0007).

- AC2: the call index is 0, 1, ... in call order, starts again in a re-execution of the node,
  and gives two calls of one execution two keys.
- AC3: a committed intent gives its stored result, and the tool is not called again.
- AC4: a known key with another run, tool or arguments raises `IntentMismatch`: no call.
- AC5: an intent left `intended` with neither read-back nor server dedup raises
  `UnknownOutcome`: no call, and it stays `intended`. With either, the decorator reconciles
  since ticket 4.4 (#146): `test_reconcile.py`.
- AC6: `after_intent` is called once with the key, after the intent's commit and before the
  request, for a call whose intent is written now, and on no other path.
- AC14: a send that fails is raised unchanged, and its intent stays `intended`.

Every decorated call is made inside a node of a compiled graph, since the key and the call
index are read from what LangGraph gives a node. `Step` is that graph: one node, whose body the
test gives, executed once and then again as a resumed worker executes a step that failed.
"""

from __future__ import annotations

import importlib
import types
from collections.abc import Callable, Mapping
from typing import Any, TypedDict

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from eoa import effects
from eoa.effects import Effectful, IntentMismatch, MemoryIntentStore, Switches, UnknownOutcome
from eoa.effects.intents import (
    INTENT_CHECK,
    INTENT_COLUMNS,
    INTENT_TABLE,
    Intent,
    IntentTransitionError,
)
from eoa.effects.key import StepFields, logical_step_key
from eoa.services.contract import LEDGER_COLUMNS
from eoa.services.ledger import Effect, MemoryLedger, args_hash
from eoa.workloads.w1 import CHARGE_EFFECT, EMAIL_EFFECT, TOOL_RETRY

RUN = "run-1"
CHARGE_ARGS = {"amount_cents": 1250}
EMAIL_ARGS = {"to": "customer@example.test", "subject": "Payment received", "body": "Thanks."}
# The switches of each fix value that sends a key (ADR 0007, Section 1), and the two
# combinations no fix value gives.
CLIENT = Switches(intent_log=True, read_back=True, server_dedup=False)
SERVER = Switches(intent_log=False, read_back=False, server_dedup=True)
BOTH = Switches(intent_log=True, read_back=True, server_dedup=True)
LOG_AND_DEDUP = Switches(intent_log=True, read_back=False, server_dedup=True)
LOG_ALONE = Switches(intent_log=True, read_back=False, server_dedup=False)
WITH_LOG = [CLIENT, BOTH, LOG_AND_DEDUP, LOG_ALONE]


class BoomError(Exception):
    """An ordinary error of a node, after which the step is executed again."""


class State(TypedDict, total=False):
    ran: int


class Sides(TypedDict, total=False):
    """The state of a graph with two nodes in one super-step, each with its own channel."""

    start: int
    left: int
    right: int


class Step:
    """One logical step: the node `act` of a compiled graph, on one thread."""

    def __init__(self, thread_id: str = RUN, retry_policy: RetryPolicy | None = None) -> None:
        self.thread_id = thread_id
        self.thread = {"configurable": {"thread_id": thread_id}}
        self.body: Callable[[], None] = lambda: None

        def act(state: State) -> State:
            self.body()
            return {"ran": state.get("ran", 0) + 1}

        builder = StateGraph(State)
        builder.add_node("act", act, retry_policy=retry_policy)
        builder.add_edge(START, "act")
        builder.add_edge("act", END)
        self.graph = builder.compile(checkpointer=InMemorySaver())

    def run(self, body: Callable[[], None]) -> None:
        """Execute the step for the first time, from the thread's input."""
        self.body = body
        self.graph.invoke({"ran": 0}, self.thread)

    def again(self, body: Callable[[], None]) -> None:
        """Execute the step again after an execution that failed, as a resumed worker does."""
        self.body = body
        self.graph.invoke(None, self.thread)

    def key(self, call_index: int) -> str:
        return logical_step_key(self.thread_id, 1, "act", ("__pregel_pull", "act"), call_index)


class Service:
    """A tool service stand-in: `call` notes the key, then fails or records the effect."""

    def __init__(self, tool: str) -> None:
        self.ledger = MemoryLedger(tool)
        self.keys: list[str] = []
        self.fail: Exception | None = None

    def call(self, run_id: str, args: Mapping[str, Any], key: str) -> Effect:
        self.keys.append(key)
        if self.fail is not None:
            raise self.fail
        return self.ledger.record(run_id, args, key)

    def read_back(self, run_id: str, key: str) -> list[Effect]:
        """The run's rows of the key: what reconcile asks when read-back is on."""
        return self.ledger.effects(run_id, key)


def fails(body: Callable[[], None]) -> Callable[[], None]:
    """`body`, then an ordinary error: the step's writes are not saved and it runs again."""

    def failing() -> None:
        body()
        raise BoomError("the node failed after its calls")

    return failing


def intended(store: MemoryIntentStore, step: Step, args: Mapping[str, Any] = CHARGE_ARGS) -> str:
    """Leave the intent of the step's first call `intended`, as a worker that died did."""
    key = step.key(0)
    store.intend(key, RUN, CHARGE_EFFECT, args_hash(args))
    return key


# --- AC2: the call index ----------------------------------------------------------------------


def test_ac2_two_calls_have_indexes_0_and_1_in_call_order_and_so_in_a_re_execution() -> None:
    step = Step()
    payments, email = Service(CHARGE_EFFECT), Service(EMAIL_EFFECT)
    effectful = Effectful(SERVER)
    charge, notify = effectful(CHARGE_EFFECT)(payments.call), effectful(EMAIL_EFFECT)(email.call)

    def two_calls() -> None:
        charge(RUN, CHARGE_ARGS)
        notify(RUN, EMAIL_ARGS)

    with pytest.raises(BoomError):
        step.run(fails(two_calls))
    step.again(two_calls)
    # The count is one per execution and shared by the two tools: 0, then 1, in both.
    assert payments.keys == [step.key(0), step.key(0)]
    assert email.keys == [step.key(1), step.key(1)]
    assert step.key(0) != step.key(1)


def test_ac2_with_the_intent_log_a_re_execution_meets_the_two_intents_of_the_first() -> None:
    step = Step()
    store = MemoryIntentStore()
    payments, email = Service(CHARGE_EFFECT), Service(EMAIL_EFFECT)
    effectful = Effectful(CLIENT, store)
    charge = effectful(CHARGE_EFFECT, payments.read_back)(payments.call)
    notify = effectful(EMAIL_EFFECT, email.read_back)(email.call)
    results: list[tuple[int, int]] = []

    def two_calls() -> None:
        results.append((charge(RUN, CHARGE_ARGS), notify(RUN, EMAIL_ARGS)))

    with pytest.raises(BoomError):
        step.run(fails(two_calls))
    step.again(two_calls)
    assert [row.idempotency_key for row in store.rows()] == [step.key(0), step.key(1)]
    assert [(row.tool, row.state) for row in store.rows()] == [
        (CHARGE_EFFECT, "committed"),
        (EMAIL_EFFECT, "committed"),
    ]
    # The second execution computed the same two keys: it sent nothing and got the two results.
    assert (payments.keys, email.keys) == ([step.key(0)], [step.key(1)])
    assert results[0] == results[1]


def test_ac2_one_tool_called_twice_gets_two_indexes_and_a_call_that_raises_uses_its_own() -> None:
    step = Step()
    payments = Service(CHARGE_EFFECT)
    charge = Effectful(SERVER)(CHARGE_EFFECT)(payments.call)

    def raise_then_call() -> None:
        payments.fail = httpx.ReadTimeout("no reply")
        with pytest.raises(httpx.ReadTimeout):
            charge(RUN, CHARGE_ARGS)
        payments.fail = None
        charge(RUN, CHARGE_ARGS)
        charge(RUN, CHARGE_ARGS)

    step.run(raise_then_call)
    assert payments.keys == [step.key(0), step.key(1), step.key(2)]
    assert len(set(payments.keys)) == 3


def test_ac2_two_nodes_of_one_super_step_each_count_their_own_calls() -> None:
    payments = Service(CHARGE_EFFECT)
    charge = Effectful(SERVER)(CHARGE_EFFECT)(payments.call)

    def twice(node: str) -> Callable[[Sides], Sides]:
        def body(state: Sides) -> Sides:
            charge(RUN, CHARGE_ARGS)
            charge(RUN, CHARGE_ARGS)
            return {node: 2}

        return body

    builder = StateGraph(Sides)
    for node in ("left", "right"):
        builder.add_node(node, twice(node))
        builder.add_edge(START, node)
        builder.add_edge(node, END)
    graph = builder.compile(checkpointer=InMemorySaver())
    graph.invoke({"start": 1}, {"configurable": {"thread_id": RUN}})
    assert sorted(payments.keys) == sorted(
        logical_step_key(RUN, 1, node, ("__pregel_pull", node), index)
        for node in ("left", "right")
        for index in (0, 1)
    )


# --- AC3: a committed intent ------------------------------------------------------------------


@pytest.mark.parametrize("switches", WITH_LOG)
def test_ac3_a_committed_intent_gives_its_stored_result_without_a_call(switches: Switches) -> None:
    step = Step()
    store = MemoryIntentStore()
    payments = Service(CHARGE_EFFECT)
    charge = Effectful(switches, store)(CHARGE_EFFECT, payments.read_back)(payments.call)
    results: list[int] = []

    def one_call() -> None:
        results.append(charge(RUN, CHARGE_ARGS))

    # The reply arrived and the node did not return: a crash at T4, T5 or T6.
    with pytest.raises(BoomError):
        step.run(fails(one_call))
    (effect,) = payments.ledger.effects(RUN)
    (row,) = store.rows()
    assert (row.idempotency_key, row.state) == (step.key(0), "committed")
    # The stored result is the service's reply: the ledger row, with its six columns.
    assert row.result == effect.to_json() and tuple(row.result) == LEDGER_COLUMNS
    step.again(one_call)
    assert results == [effect.effect_id, effect.effect_id]
    assert payments.keys == [step.key(0)], "the tool was called again"
    assert store.rows() == [row]


def test_ac3_a_retry_in_the_same_worker_gets_the_stored_result_too() -> None:
    step = Step(retry_policy=TOOL_RETRY)
    store = MemoryIntentStore()
    payments = Service(CHARGE_EFFECT)
    charge = Effectful(CLIENT, store)(CHARGE_EFFECT, payments.read_back)(payments.call)
    results: list[int] = []

    def call_then_lose_the_connection_once() -> None:
        results.append(charge(RUN, CHARGE_ARGS))
        if len(results) == 1:
            raise ConnectionResetError("reset after the reply")

    step.run(call_then_lose_the_connection_once)
    assert len(results) == 2 and results[0] == results[1]
    assert payments.keys == [step.key(0)]


def test_ac3_a_committed_intent_without_an_effect_id_is_refused() -> None:
    step = Step()
    store = MemoryIntentStore()
    key = intended(store, step)
    store.commit(key, {"tool": CHARGE_EFFECT})
    payments = Service(CHARGE_EFFECT)
    charge = Effectful(CLIENT, store)(CHARGE_EFFECT, payments.read_back)(payments.call)
    with pytest.raises(ValueError, match="effect_id"):
        step.run(lambda: charge(RUN, CHARGE_ARGS))
    assert payments.keys == []


# --- AC4: a known key with other arguments ----------------------------------------------------


@pytest.mark.parametrize("state", ["intended", "committed"])
@pytest.mark.parametrize(
    ("run_id", "tool", "args", "differing"),
    [
        (RUN, CHARGE_EFFECT, {"amount_cents": 999}, ("args_hash",)),
        ("run-2", CHARGE_EFFECT, CHARGE_ARGS, ("run_id",)),
        (RUN, EMAIL_EFFECT, CHARGE_ARGS, ("tool",)),
        ("run-2", EMAIL_EFFECT, {"amount_cents": 999}, ("run_id", "tool", "args_hash")),
    ],
)
def test_ac4_a_known_key_with_another_call_raises_intent_mismatch_and_makes_no_call(
    run_id: str, tool: str, args: Mapping[str, Any], differing: tuple[str, ...], state: str
) -> None:
    step = Step()
    store = MemoryIntentStore()
    key = intended(store, step)
    if state == "committed":
        store.commit(key, MemoryLedger(CHARGE_EFFECT).record(RUN, CHARGE_ARGS, key).to_json())
    before = store.rows()
    service = Service(tool)
    reads: list[tuple[str, str]] = []

    def read_back(run: str, asked: str) -> list[Effect]:
        reads.append((run, asked))
        return service.read_back(run, asked)

    call = Effectful(CLIENT, store)(tool, read_back)(service.call)
    with pytest.raises(IntentMismatch) as caught:
        step.run(lambda: call(run_id, args))
    assert (caught.value.key, caught.value.differing) == (key, differing)
    # No call of the tool and none of read-back: the row itself differs from the call.
    assert service.keys == [] and reads == [], "a call was made"
    assert caught.value.read_back is False
    assert store.rows() == before, "the row changed"
    assert effects.IntentMismatch is IntentMismatch


def test_ac4_tool_retry_does_not_retry_an_intent_mismatch() -> None:
    step = Step(retry_policy=TOOL_RETRY)
    store = MemoryIntentStore()
    intended(store, step)
    attempts: list[int] = []
    payments = Service(CHARGE_EFFECT)
    charge = Effectful(CLIENT, store)(CHARGE_EFFECT, payments.read_back)(payments.call)

    def other_arguments() -> None:
        attempts.append(1)
        charge(RUN, {"amount_cents": 999})

    with pytest.raises(IntentMismatch):
        step.run(other_arguments)
    assert attempts == [1]


# --- AC5: an intent left intended -------------------------------------------------------------


def test_ac5_an_intent_left_intended_with_neither_read_back_nor_dedup_is_unknown() -> None:
    """The safe side, since ticket 4.4 (#146) only where reconcile has no other path.

    Ticket 4.3 raised `UnknownOutcome` under every value of the switches, before reconcile
    existed. Read-back and the resend are in `test_reconcile.py`; what is left of this
    criterion is the combination with neither (ADR 0007, Section 3, step 3).
    """
    step = Step(retry_policy=TOOL_RETRY)
    store = MemoryIntentStore()
    key = intended(store, step)
    payments = Service(CHARGE_EFFECT)
    hooked: list[str] = []
    charge = Effectful(LOG_ALONE, store, after_intent=hooked.append)(CHARGE_EFFECT)(payments.call)
    attempts: list[int] = []

    def one_call() -> None:
        attempts.append(1)
        charge(RUN, CHARGE_ARGS)

    with pytest.raises(UnknownOutcome) as caught:
        step.run(one_call)
    assert caught.value.key == key and key in str(caught.value)
    assert payments.keys == [] and payments.ledger.effects(RUN) == []
    assert store.rows() == [Intent(key, RUN, CHARGE_EFFECT, args_hash(CHARGE_ARGS))]
    # Not a connection error: `TOOL_RETRY` does not execute the node again. No hook either.
    assert attempts == [1] and hooked == []
    assert effects.UnknownOutcome is UnknownOutcome


# --- AC6: the hook at T1 ----------------------------------------------------------------------


def test_ac6_after_intent_is_called_once_with_the_key_between_the_commit_and_the_request() -> None:
    step = Step()
    store = MemoryIntentStore()
    payments = Service(CHARGE_EFFECT)
    seen: list[tuple[str, list[Intent], list[str]]] = []

    def after_intent(key: str) -> None:
        # What is durable and what was sent, at T1.
        seen.append((key, store.rows(), list(payments.keys)))

    effectful = Effectful(CLIENT, store, after_intent=after_intent)
    charge = effectful(CHARGE_EFFECT, payments.read_back)(payments.call)
    with pytest.raises(BoomError):
        step.run(fails(lambda: charge(RUN, CHARGE_ARGS)))
    key = step.key(0)
    assert seen == [(key, [Intent(key, RUN, CHARGE_EFFECT, args_hash(CHARGE_ARGS))], [])]
    assert payments.keys == [key]
    # The step executed again returns the stored result: it never crosses T1.
    step.again(lambda: charge(RUN, CHARGE_ARGS))
    assert len(seen) == 1 and payments.keys == [key]


def test_ac6_a_worker_that_dies_in_the_hook_has_sent_nothing_and_left_its_intent() -> None:
    step = Step()
    store = MemoryIntentStore()
    payments = Service(CHARGE_EFFECT)

    def die(key: str) -> None:
        raise BoomError(f"killed at T1 with {key}")

    effectful = Effectful(CLIENT, store, after_intent=die)
    charge = effectful(CHARGE_EFFECT, payments.read_back)(payments.call)
    with pytest.raises(BoomError, match=step.key(0)):
        step.run(lambda: charge(RUN, CHARGE_ARGS))
    assert payments.keys == []
    assert [(row.idempotency_key, row.state) for row in store.rows()] == [(step.key(0), "intended")]


def test_ac6_the_hook_is_none_by_default_and_not_called_without_an_intent_log() -> None:
    assert Effectful(SERVER).after_intent is None
    assert Effectful(CLIENT, MemoryIntentStore()).after_intent is None
    step = Step()
    hooked: list[str] = []
    payments = Service(CHARGE_EFFECT)
    charge = Effectful(SERVER, after_intent=hooked.append)(CHARGE_EFFECT)(payments.call)
    step.run(lambda: charge(RUN, CHARGE_ARGS))
    assert hooked == [] and payments.keys == [step.key(0)]


# --- AC14: a send that fails ------------------------------------------------------------------


def http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://payments/effects")
    return httpx.HTTPStatusError(
        f"status {status}", request=request, response=httpx.Response(status, request=request)
    )


@pytest.mark.parametrize("switches", WITH_LOG)
@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout("no reply within the timeout"),
        httpx.ConnectError("connection refused"),
        httpx.RemoteProtocolError("the server closed the connection"),
        http_error(500),
        http_error(409),
        http_error(422),
    ],
    ids=["timeout", "connect", "closed", "500", "409", "422"],
)
def test_ac14_a_send_that_fails_is_raised_unchanged_and_its_intent_stays_intended(
    error: Exception, switches: Switches
) -> None:
    step = Step()
    store = MemoryIntentStore()
    payments = Service(CHARGE_EFFECT)
    payments.fail = error
    charge = Effectful(switches, store)(CHARGE_EFFECT, payments.read_back)(payments.call)
    with pytest.raises(type(error)) as caught:
        step.run(lambda: charge(RUN, CHARGE_ARGS))
    assert caught.value is error
    key = step.key(0)
    assert payments.keys == [key]
    assert store.rows() == [Intent(key, RUN, CHARGE_EFFECT, args_hash(CHARGE_ARGS))]
    assert store.rows()[0].state == "intended" and store.rows()[0].result is None


def test_ac14_without_an_intent_log_the_error_is_raised_unchanged_too() -> None:
    step = Step()
    payments = Service(CHARGE_EFFECT)
    payments.fail = httpx.ReadTimeout("no reply within the timeout")
    charge = Effectful(SERVER)(CHARGE_EFFECT)(payments.call)
    with pytest.raises(httpx.ReadTimeout) as caught:
        step.run(lambda: charge(RUN, CHARGE_ARGS))
    assert caught.value is payments.fail


# --- the store and the table ------------------------------------------------------------------


def test_the_store_has_two_transitions_and_no_other() -> None:
    store = MemoryIntentStore()
    row, written = store.intend("k", RUN, CHARGE_EFFECT, "h")
    assert written and row == Intent("k", RUN, CHARGE_EFFECT, "h", "intended", None)
    # A second intent for the key finds the row and leaves it, whatever it is asked with.
    assert store.intend("k", "run-2", EMAIL_EFFECT, "other") == (row, False)
    store.commit("k", {"effect_id": 7})
    committed = store.get("k")
    assert committed == Intent("k", RUN, CHARGE_EFFECT, "h", "committed", {"effect_id": 7})
    # A committed row never changes, and a key without a row cannot be committed.
    for key in ("k", "absent"):
        with pytest.raises(IntentTransitionError, match=key):
            store.commit(key, {"effect_id": 8})
    assert store.rows() == [committed] and store.get("absent") is None


def test_an_intent_holds_a_result_exactly_when_it_is_committed() -> None:
    with pytest.raises(ValueError, match="committed"):
        Intent("k", RUN, CHARGE_EFFECT, "h", "committed", None)
    with pytest.raises(ValueError, match="committed"):
        Intent("k", RUN, CHARGE_EFFECT, "h", "intended", {"effect_id": 1})
    with pytest.raises(ValueError, match="unknown"):
        Intent("k", RUN, CHARGE_EFFECT, "h", "unknown", None)


def test_the_table_is_the_one_adr_0007_states() -> None:
    assert INTENT_TABLE == "effect_intents"
    assert dict(INTENT_COLUMNS) == {
        "idempotency_key": "TEXT PRIMARY KEY",
        "run_id": "TEXT NOT NULL",
        "tool": "TEXT NOT NULL",
        "args_hash": "TEXT NOT NULL",
        "state": "TEXT NOT NULL CHECK (state IN ('intended', 'committed'))",
        "result": "JSONB NULL",
        "intended_at": "TIMESTAMPTZ NOT NULL DEFAULT now()",
        "committed_at": "TIMESTAMPTZ NULL",
    }
    assert INTENT_CHECK == "CHECK ((state = 'committed') = (result IS NOT NULL))"


def test_the_decorator_takes_a_store_exactly_when_its_intent_log_is_on() -> None:
    with pytest.raises(ValueError, match="needs its store"):
        Effectful(CLIENT)
    with pytest.raises(ValueError, match="takes no store"):
        Effectful(SERVER, MemoryIntentStore())


def test_a_call_counted_where_langgraph_gives_no_execution_info_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard of `CallCounter.take`: without an execution there is nothing to count in.

    LangGraph gives every node execution its `ExecutionInfo`, so no graph reaches the guard,
    and outside any runnable `get_config()` raises before the count is asked. It holds for a
    runtime without the info (LangGraph's default one), given here in place of the node's.
    """
    module = importlib.import_module("eoa.effects.effectful")
    monkeypatch.setattr(module, "get_runtime", lambda: types.SimpleNamespace(execution_info=None))
    counter = module.CallCounter()
    fields = StepFields(
        thread_id="t-1", step=2, node="charge", task_path=("__pregel_pull", "charge")
    )
    with pytest.raises(module.OutsideNodeError, match="outside a node execution"):
        counter.take(fields)
    assert issubclass(module.OutsideNodeError, LookupError)
    assert counter._counts == {}, "a refused call used an index"
