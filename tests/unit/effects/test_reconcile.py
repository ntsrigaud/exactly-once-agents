"""Reconcile: what the decorator does with its own intent left `intended` (ticket 4.4; ADR 0007).

ADR 0007, Section 3, in its order: read back by key when read-back is on; send with the same
key when the server deduplicates or read-back answered with no row; `unknown` when neither is
available. Each path runs here on an in-memory store and a stand-in for the service (AC9).

- AC2: read-back finds the effect: the intent is committed with that row, and no call is made.
- AC3: read-back off and server dedup on: the call is sent again with the same key.
- AC4: neither: `UnknownOutcome`, no call, and the intent stays `intended`.
- AC5 (T1's path): read-back answers with no row: the call is sent with the key, once.
- AC6 (T3's path): the retry `TOOL_RETRY` makes in the same worker reconciles.
- AC8 (the `client` limit): a request still in flight at read-back gives a second row under
  `client`, and one row when the service deduplicates.
- AC11: a row read back with another `args_hash` raises `IntentMismatch`; a 404 means
  read-back is not available; a failure inside reconcile, a read-back reply the client cannot
  parse included, is raised unchanged, and the intent stays `intended`.

Every decorated call is made inside a node of a compiled graph, as in `test_intent_log.py`.
The last test runs W1 through the worker's own binding (`worker.bind_tools`), which gives each
tool the read-back of its own service.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any, TypedDict

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from eoa.effects import Effectful, IntentMismatch, MemoryIntentStore, Switches, UnknownOutcome
from eoa.effects.intents import Intent
from eoa.effects.key import logical_step_key
from eoa.runtime import worker
from eoa.runtime.crashpoints import CrashPointSaver
from eoa.services.client import ServiceClient
from eoa.services.contract import RunConfig
from eoa.services.ledger import Effect, MemoryLedger, args_hash
from eoa.workloads.w1 import CHARGE_EFFECT, EMAIL_EFFECT, TOOL_RETRY

RUN = "run-1"
CHARGE_ARGS = {"amount_cents": 1250}
# What W1's `notify` sends for the worker's input (`tests/unit/runtime/test_worker_binding.py`).
EMAIL_ARGS = {
    "to": "customer@example.test",
    "subject": "Payment received",
    "body": "We charged 1250 cents to your card.",
}
CLIENT = Switches(intent_log=True, read_back=True, server_dedup=False)
BOTH = Switches(intent_log=True, read_back=True, server_dedup=True)
# The two combinations no fix value gives (ADR 0007, Section 1, The decorator's switches).
LOG_AND_DEDUP = Switches(intent_log=True, read_back=False, server_dedup=True)
LOG_ALONE = Switches(intent_log=True, read_back=False, server_dedup=False)
READ_BACK = [CLIENT, BOTH]


class State(TypedDict, total=False):
    ran: int


class Step:
    """One logical step: the node `act` of a compiled graph, on one thread."""

    def __init__(self, retry_policy: RetryPolicy | None = None) -> None:
        self.thread = {"configurable": {"thread_id": RUN}}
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

    @property
    def key(self) -> str:
        return logical_step_key(RUN, 1, "act", ("__pregel_pull", "act"), 0)


class Service:
    """A payments stand-in with a ledger: `call` and `read_back`, as `ServiceClient` has them.

    `dedup` makes it perform a key once and answer a known key with the row it holds, as a
    service with `dedup` on does. `fail` ends every call before anything is recorded,
    `lose_reply` ends the next call after its row is recorded (the `lost_reply` fault), and
    `read_fail` ends every read-back.
    """

    def __init__(self, *, dedup: bool = False, tool: str = CHARGE_EFFECT) -> None:
        self.ledger = MemoryLedger(tool)
        self.dedup = dedup
        self.keys: list[str] = []
        self.reads: list[tuple[str, str]] = []
        self.fail: Exception | None = None
        self.lose_reply: Exception | None = None
        self.read_fail: Exception | None = None

    def call(self, run_id: str, args: Mapping[str, Any], key: str) -> Effect:
        self.keys.append(key)
        if self.fail is not None:
            raise self.fail
        held = self.ledger.effects(run_id, key) if self.dedup else []
        effect = held[0] if held else self.ledger.record(run_id, args, key)
        if self.lose_reply is not None:
            error, self.lose_reply = self.lose_reply, None
            raise error
        return effect

    def read_back(self, run_id: str, key: str) -> list[Effect]:
        self.reads.append((run_id, key))
        if self.read_fail is not None:
            raise self.read_fail
        return self.ledger.effects(run_id, key)


class Reconciled:
    """A step whose first call left its intent `intended`, and the decorated tool that meets it."""

    def __init__(
        self,
        switches: Switches,
        *,
        dedup: bool = False,
        args: Mapping[str, Any] = CHARGE_ARGS,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        self.step = Step(retry_policy)
        self.key = self.step.key
        self.store = MemoryIntentStore()
        self.service = Service(dedup=dedup)
        self.hooked: list[str] = []
        self.results: list[int] = []
        self.attempts = 0
        # What a worker that died between its intent's commit and its reply leaves.
        self.store.intend(self.key, RUN, CHARGE_EFFECT, args_hash(args))
        effectful = Effectful(switches, self.store, after_intent=self.hooked.append)
        self.charge = effectful(CHARGE_EFFECT, self.service.read_back)(self.service.call)

    def call(self) -> None:
        self.attempts += 1
        self.results.append(self.charge(RUN, CHARGE_ARGS))

    def run(self) -> None:
        self.step.run(self.call)

    @property
    def intent(self) -> Intent:
        (row,) = self.store.rows()
        return row

    def performed(self) -> Effect:
        """The effect of a first call the dead worker made: in the ledger, under the key."""
        return self.service.ledger.record(RUN, CHARGE_ARGS, self.key)


def http_error(status: int, method: str = "POST") -> httpx.HTTPStatusError:
    request = httpx.Request(method, "http://payments/effects")
    return httpx.HTTPStatusError(
        f"status {status}", request=request, response=httpx.Response(status, request=request)
    )


def left_intended(case: Reconciled) -> bool:
    return case.intent == Intent(case.key, RUN, CHARGE_EFFECT, args_hash(CHARGE_ARGS))


# --- AC2: read-back finds the effect ----------------------------------------------------------


@pytest.mark.parametrize("switches", READ_BACK)
def test_ac2_read_back_finds_the_effect_and_commits_the_intent_without_a_call(
    switches: Switches,
) -> None:
    case = Reconciled(switches, dedup=switches.server_dedup)
    effect = case.performed()
    case.run()
    assert case.service.reads == [(RUN, case.key)]
    assert case.service.keys == [], "the tool was called again"
    # The intent holds the row read back, as it would hold the reply, and the tool returns it.
    assert (case.intent.state, case.intent.result) == ("committed", effect.to_json())
    assert case.results == [effect.effect_id]
    assert case.service.ledger.effects(RUN) == [effect]
    assert case.hooked == [], "reconcile crossed T1"


def test_ac2_the_oldest_row_read_back_is_the_result() -> None:
    case = Reconciled(CLIENT)
    oldest, later = case.performed(), case.performed()
    assert oldest.effect_id < later.effect_id
    case.run()
    assert case.results == [oldest.effect_id] and case.intent.result == oldest.to_json()
    assert case.service.keys == []


def test_ac2_a_step_executed_again_after_reconcile_gets_the_stored_result() -> None:
    case = Reconciled(CLIENT)
    effect = case.performed()
    case.run()
    # Committed now: a further execution with the key reads the intent, not the service.
    other = Step()
    other.run(case.call)
    assert case.results == [effect.effect_id, effect.effect_id]
    assert (case.service.reads, case.service.keys) == ([(RUN, case.key)], [])


# --- AC5, T1's path: read-back answers with no row --------------------------------------------


@pytest.mark.parametrize("switches", READ_BACK)
def test_ac5_an_empty_read_back_sends_the_call_once_with_the_same_key(switches: Switches) -> None:
    case = Reconciled(switches, dedup=switches.server_dedup)
    case.run()
    # Read-back first, then the send: one order for `client` and `both`.
    assert case.service.reads == [(RUN, case.key)]
    assert case.service.keys == [case.key]
    (effect,) = case.service.ledger.effects(RUN)
    assert effect.idempotency_key == case.key
    assert (case.intent.state, case.intent.result) == ("committed", effect.to_json())
    assert case.results == [effect.effect_id]
    assert case.hooked == [], "reconcile crossed T1"


# --- AC3: read-back off, server dedup on ------------------------------------------------------


def test_ac3_without_read_back_the_call_is_sent_again_and_takes_the_stored_reply() -> None:
    case = Reconciled(LOG_AND_DEDUP, dedup=True)
    effect = case.performed()
    case.run()
    assert case.service.reads == [], "read-back is off and was asked"
    assert case.service.keys == [case.key]
    # The service performed the key once: its stored reply is the result, and the one row.
    assert case.service.ledger.effects(RUN) == [effect]
    assert (case.intent.state, case.intent.result) == ("committed", effect.to_json())
    assert case.results == [effect.effect_id]


def test_ac3_without_read_back_a_call_the_service_never_performed_is_performed_once() -> None:
    case = Reconciled(LOG_AND_DEDUP, dedup=True)
    case.run()
    assert (case.service.reads, case.service.keys) == ([], [case.key])
    (effect,) = case.service.ledger.effects(RUN)
    assert case.intent.result == effect.to_json() and case.results == [effect.effect_id]


# --- AC4: neither read-back nor server dedup --------------------------------------------------


def test_ac4_with_neither_reconcile_raises_unknown_outcome_and_makes_no_call() -> None:
    case = Reconciled(LOG_ALONE, retry_policy=TOOL_RETRY)
    with pytest.raises(UnknownOutcome) as caught:
        case.run()
    assert caught.value.key == case.key and case.key in str(caught.value)
    assert (case.service.reads, case.service.keys) == ([], [])
    assert case.service.ledger.effects(RUN) == []
    assert left_intended(case)
    # Not a connection error: `TOOL_RETRY` does not execute the node again. No hook either.
    assert case.attempts == 1 and case.hooked == []
    # Every later execution meets the same row and fails the same way, with the same key.
    with pytest.raises(UnknownOutcome) as again:
        case.step.again(case.call)
    assert again.value.key == case.key and case.service.keys == []


# --- AC11: read-back with another hash, read-back not available, a failure --------------------


@pytest.mark.parametrize("switches", READ_BACK)
def test_ac11_a_row_read_back_with_another_args_hash_raises_intent_mismatch_and_makes_no_call(
    switches: Switches,
) -> None:
    case = Reconciled(switches, dedup=switches.server_dedup)
    other = case.service.ledger.record(RUN, {"amount_cents": 999}, case.key)
    with pytest.raises(IntentMismatch) as caught:
        case.run()
    assert (caught.value.key, caught.value.differing) == (case.key, ("args_hash",))
    assert case.service.reads == [(RUN, case.key)]
    assert case.service.keys == [], "a call was made"
    assert case.service.ledger.effects(RUN) == [other]
    assert left_intended(case)


def test_ac11_a_404_of_read_back_under_client_is_unknown_and_makes_no_call() -> None:
    case = Reconciled(CLIENT)
    case.service.read_fail = http_error(404, "GET")
    with pytest.raises(UnknownOutcome) as caught:
        case.run()
    # Read-back was asked and is not available, as if it were off: neither is left.
    assert caught.value.key == case.key
    assert (case.service.reads, case.service.keys) == ([(RUN, case.key)], [])
    assert left_intended(case)


def test_ac11_a_404_of_read_back_under_both_resends_with_the_key() -> None:
    case = Reconciled(BOTH, dedup=True)
    effect = case.performed()
    case.service.read_fail = http_error(404, "GET")
    case.run()
    # The path of read-back off: the resend, which the service's dedup makes safe.
    assert (case.service.reads, case.service.keys) == ([(RUN, case.key)], [case.key])
    assert case.service.ledger.effects(RUN) == [effect]
    assert (case.intent.state, case.results) == ("committed", [effect.effect_id])


READ_FAILURES = [
    httpx.ReadTimeout("no reply within the timeout"),
    httpx.ConnectError("connection refused"),
    http_error(500, "GET"),
    http_error(503, "GET"),
]


@pytest.mark.parametrize("switches", READ_BACK)
@pytest.mark.parametrize("error", READ_FAILURES, ids=["timeout", "connect", "500", "503"])
def test_ac11_a_read_back_that_fails_is_raised_unchanged_and_the_intent_stays_intended(
    error: Exception, switches: Switches
) -> None:
    case = Reconciled(switches, dedup=switches.server_dedup)
    case.service.read_fail = error
    with pytest.raises(type(error)) as caught:
        case.run()
    assert caught.value is error
    # No resend after a read-back that failed, under `both` either: the order is kept.
    assert (case.service.reads, case.service.keys) == ([(RUN, case.key)], [])
    assert left_intended(case)


class RepliesWith(ServiceClient):
    """The real client of a service that answers every request with HTTP 200 and one body."""

    def __init__(self, body: bytes) -> None:
        def reply(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=body, request=request)

        self._http = httpx.Client(base_url="http://payments", transport=httpx.MockTransport(reply))


def malformed_replies() -> dict[str, tuple[bytes, type[Exception]]]:
    """Read-back replies the client cannot parse, each with the error its parsing ends by."""
    row = MemoryLedger(CHARGE_EFFECT).record(RUN, CHARGE_ARGS, "a-key").to_json()

    def effects(*rows: Mapping[str, Any]) -> bytes:
        return json.dumps({"effects": list(rows)}).encode()

    return {
        "not JSON": (b"<html>bad gateway</html>", json.JSONDecodeError),
        "no effects": (b"{}", KeyError),
        "effects is no list": (b'{"effects": 7}', TypeError),
        "a row without its fields": (effects({"effect_id": row["effect_id"]}), KeyError),
        "a row with an unknown field": (effects({**row, "refunded": True}), TypeError),
        "a row whose date is none": (effects({**row, "committed_at": "yesterday"}), ValueError),
    }


MALFORMED = malformed_replies()


@pytest.mark.parametrize("switches", READ_BACK)
@pytest.mark.parametrize("reply", sorted(MALFORMED))
def test_ac11_a_read_back_reply_that_cannot_be_parsed_is_raised_and_the_intent_stays_intended(
    reply: str, switches: Switches
) -> None:
    body, raised = MALFORMED[reply]
    case = Reconciled(switches, dedup=switches.server_dedup)
    answered = case.charge
    left: list[Exception] = []
    # The same step and store, with the read-back of the real client: its parsing fails.
    with RepliesWith(body) as client:

        def read_back(run_id: str, key: str) -> list[Effect]:
            """The client's read-back, which notes the error it ends by: made in the client."""
            try:
                return client.read_back(run_id, key)
            except Exception as error:
                left.append(error)
                raise

        effectful = Effectful(switches, case.store, after_intent=case.hooked.append)
        case.charge = effectful(CHARGE_EFFECT, read_back)(case.service.call)
        with pytest.raises(raised) as caught:
            case.run()
    # The parsing's own error, of the type its parsing ends by: read-back was asked once, and
    # what left the call is the very error that left the client, not one made of it.
    assert [type(error) for error in left] == [raised], left
    assert caught.value is left[0], repr(caught.value)
    # No send after a reply that says nothing, under `both` either, and no transition.
    assert case.service.keys == [], "a call was made"
    assert case.service.ledger.effects(RUN) == []
    assert left_intended(case) and case.hooked == []
    # A later execution with the key reconciles again: it reads back, and then ends the step.
    case.charge = answered
    case.step.again(case.call)
    (effect,) = case.service.ledger.effects(RUN)
    assert (case.service.reads, case.service.keys) == ([(RUN, case.key)], [case.key])
    assert (case.intent.state, case.results) == ("committed", [effect.effect_id])


SEND_FAILURES = [
    httpx.ReadTimeout("no reply within the timeout"),
    httpx.ConnectError("connection refused"),
    http_error(500),
    http_error(409),
    http_error(422),
]


@pytest.mark.parametrize("switches", [CLIENT, BOTH, LOG_AND_DEDUP])
@pytest.mark.parametrize("error", SEND_FAILURES, ids=["timeout", "connect", "500", "409", "422"])
def test_ac11_a_resend_that_fails_is_raised_unchanged_and_the_intent_stays_intended(
    error: Exception, switches: Switches
) -> None:
    case = Reconciled(switches, dedup=switches.server_dedup)
    case.service.fail = error
    with pytest.raises(type(error)) as caught:
        case.run()
    assert caught.value is error
    assert case.service.keys == [case.key]
    assert left_intended(case)
    # The next execution of the step with that key reconciles again, and ends it.
    case.service.fail = None
    case.step.again(case.call)
    (effect,) = case.service.ledger.effects(RUN)
    assert case.service.keys == [case.key, case.key]
    assert (case.intent.state, case.results) == ("committed", [effect.effect_id])


# --- AC6, T3's path: the retry in the same worker ---------------------------------------------


@pytest.mark.parametrize("switches", [CLIENT, BOTH, LOG_AND_DEDUP])
def test_ac6_a_lost_reply_retried_by_tool_retry_reconciles_to_one_effect(
    switches: Switches,
) -> None:
    step = Step(retry_policy=TOOL_RETRY)
    store = MemoryIntentStore()
    service = Service(dedup=switches.server_dedup)
    # The service commits the row, then resets the connection: the first call sees no reply.
    service.lose_reply = httpx.RemoteProtocolError("the server closed the connection")
    charge = Effectful(switches, store)(CHARGE_EFFECT, service.read_back)(service.call)
    results: list[int] = []
    step.run(lambda: results.append(charge(RUN, CHARGE_ARGS)))
    (effect,) = service.ledger.effects(RUN)
    assert results == [effect.effect_id]
    (row,) = store.rows()
    assert (row.idempotency_key, row.state, row.result) == (step.key, "committed", effect.to_json())
    if switches.read_back:
        # The retried call read the committed row back and made no second call.
        assert (service.keys, service.reads) == ([step.key], [(RUN, step.key)])
    else:
        # It sent the call again with the same key and got the stored reply.
        assert (service.keys, service.reads) == ([step.key, step.key], [])


# --- AC8: the limit of `client`, a request still in flight at read-back -----------------------


class InFlight(Service):
    """A service whose first call times out at the client and commits at the service later."""

    def __init__(self, *, dedup: bool = False) -> None:
        super().__init__(dedup=dedup)
        self.held: list[tuple[str, Mapping[str, Any], str]] = []

    def call(self, run_id: str, args: Mapping[str, Any], key: str) -> Effect:
        if not self.keys:
            self.keys.append(key)
            self.held.append((run_id, args, key))
            raise httpx.ReadTimeout("no reply within the timeout")
        return super().call(run_id, args, key)

    def commit_late(self) -> None:
        """The first request ends at the service, after the client and its worker left."""
        for run_id, args, key in self.held:
            if not (self.dedup and self.ledger.effects(run_id, key)):
                self.ledger.record(run_id, args, key)


@pytest.mark.parametrize(("switches", "rows"), [(CLIENT, 2), (BOTH, 1)])
def test_ac8_a_request_in_flight_at_read_back_is_a_second_row_under_client_only(
    switches: Switches, rows: int
) -> None:
    step = Step()
    store = MemoryIntentStore()
    service = InFlight(dedup=switches.server_dedup)
    charge = Effectful(switches, store)(CHARGE_EFFECT, service.read_back)(service.call)
    with pytest.raises(httpx.ReadTimeout):
        step.run(lambda: charge(RUN, CHARGE_ARGS))
    # The restarted worker: read-back answers with no row, and the call is sent again.
    step.again(lambda: charge(RUN, CHARGE_ARGS))
    assert (service.reads, service.keys) == ([(RUN, step.key)], [step.key, step.key])
    service.commit_late()
    ledger = service.ledger.effects(RUN)
    assert len(ledger) == rows and {effect.idempotency_key for effect in ledger} == {step.key}


# --- the decorator's arguments ----------------------------------------------------------------


@pytest.mark.parametrize("switches", READ_BACK)
def test_a_tool_decorated_with_read_back_on_needs_its_read_back(switches: Switches) -> None:
    service = Service()
    effectful = Effectful(switches, MemoryIntentStore())
    with pytest.raises(ValueError, match="read-back is on"):
        effectful(CHARGE_EFFECT)
    assert callable(effectful(CHARGE_EFFECT, service.read_back)(service.call))


@pytest.mark.parametrize("switches", [LOG_AND_DEDUP, LOG_ALONE])
def test_with_read_back_off_a_read_back_given_is_never_asked(switches: Switches) -> None:
    case = Reconciled(switches, dedup=switches.server_dedup)
    if switches.server_dedup:
        case.run()
    else:
        with pytest.raises(UnknownOutcome):
            case.run()
    assert case.service.reads == []
    assert callable(Effectful(switches, MemoryIntentStore())(CHARGE_EFFECT)(case.service.call))


# --- the worker's binding ---------------------------------------------------------------------


class MemoryCrashSaver(CrashPointSaver, InMemorySaver):
    """The in-memory checkpointer with the crash points' hooks, as the worker needs it."""


@pytest.mark.parametrize("fix", ["client", "both"])
def test_the_worker_gives_each_tool_the_read_back_of_its_own_service(fix: str) -> None:
    """W1 through `worker.bind_tools`, with the intents of both calls left `intended`.

    The dead worker's `charge` reached the payments service and its `notify` never reached
    the email service: `charge` is read back and not called, `notify` is read back, has no
    row, and is sent once with its key.
    """
    config = RunConfig(run_id=f"reconcile-{fix}", durability="sync", fault="none", fix=fix)
    charge_key = logical_step_key(config.run_id, 2, "charge", ("__pregel_pull", "charge"), 0)
    notify_key = logical_step_key(config.run_id, 3, "notify", ("__pregel_pull", "notify"), 0)
    charge_args = {"amount_cents": worker.AMOUNT_CENTS}
    payments = Service(dedup=fix == "both")
    email = Service(dedup=fix == "both", tool=EMAIL_EFFECT)
    store = MemoryIntentStore()
    store.intend(charge_key, config.run_id, CHARGE_EFFECT, args_hash(charge_args))
    charged = payments.ledger.record(config.run_id, charge_args, charge_key)
    store.intend(notify_key, config.run_id, EMAIL_EFFECT, args_hash(EMAIL_ARGS))
    tools = worker.bind_tools(config, payments, email, store)
    final = worker.run(config, 0, MemoryCrashSaver(), tools)
    assert final["done"] is True and final["charge_id"] == charged.effect_id
    assert (payments.reads, payments.keys) == ([(config.run_id, charge_key)], [])
    assert (email.reads, email.keys) == ([(config.run_id, notify_key)], [notify_key])
    assert payments.ledger.effects(config.run_id) == [charged]
    (sent,) = email.ledger.effects(config.run_id)
    assert (sent.idempotency_key, final["email_id"]) == (notify_key, sent.effect_id)
    assert [row.state for row in store.rows() if row.run_id == config.run_id] == ["committed"] * 2
