"""The effectful decorator: each tool call under its logical-step key (ADR 0007, Sections 1, 2).

`Effectful(switches, store)(tool)(send)` wraps `send`, the function that performs one call of
the ledger tool `tool` at its service (`ServiceClient.call`), and returns the tool as the
workload calls it: `call(run_id, args)`, which returns the effect id. The worker wraps the tools
where it binds them (`eoa.runtime.worker`); the workload is not edited.

For each call the decorator computes the key of ADR 0002 from the config of the node that makes
the call and from the call's index in that node execution, and sends the call with that key.

**With the intent log on** (ADR 0007, Section 2, What the decorator does for a call):

1. It writes the intent under the key, or finds the row the key already has. A row that
   differs from the call in `run_id`, `tool` or `args_hash` raises `IntentMismatch`, whatever
   its state, and no call is made.
2. The row was written now: it calls `after_intent(key)` when it was given that hook (the T1
   seam of Section 6), sends the call with the key, marks the intent `committed` with the
   reply, and returns the reply's `effect_id`. A send that fails (a connection error, a
   timeout, an HTTP error status) is raised unchanged and the intent stays `intended`.
3. The row existed and is `committed`: it returns the stored `effect_id` and makes no call.
4. The row existed and is `intended`: reconcile (Section 3), which is ticket 4.4's (#146).
   Until then this decorator takes the safe side under every value of its switches: it raises
   `UnknownOutcome`, makes no call, and leaves the intent `intended`. The `read_back` and
   `server_dedup` switches are held for that ticket's read-back and resend paths.

**With the intent log off** the call is sent with its key and nothing is stored: a step
executed again sends the call again with the same key (fix `server`).

`args_hash` is `eoa.services.ledger.args_hash` of the arguments as the decorated tool gives
them to `send`: the mapping that becomes `"args"` in the request body, not the request's bytes.

**The call index** (ADR 0007, Section 1, the contract). The i-th call a node makes through one
`Effectful` in one execution has index i - 1, whatever tool it calls: the count is shared by the
tools of one `Effectful`. A call takes its index when it enters the decorator, so a call that
raises has used it. The count starts again at 0 in every execution of the node, and it is kept
in this process's memory only: never stored, never sent, never read from a store.

An execution is one call of the node's function by LangGraph for one task. LangGraph gives each
one its own `ExecutionInfo` (`langgraph.runtime.get_runtime().execution_info`): the task's
preparation makes one, and the retry loop replaces it on every pass with `node_attempt` set to
the pass's number (`langgraph/pregel/_retry.py` at 1.3.4, `patch_execution_info`). So an
`ExecutionInfo` that is not the object the count was started for is the mark of a new
execution: a retry by a `RetryPolicy` in the same process, whose `node_attempt` is the next
one, and a resume or a re-submission, whose `node_attempt` is 1 again. The count is kept per
logical step (thread, step, node, path), so two nodes of one super-step, which run side by
side, each have their own.

Two tasks that share thread, step, node and path (two calls of one subgraph, the limit ADR 0002
names) would share one count and one set of keys: the decorator does not handle that case.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from langgraph.config import get_config
from langgraph.runtime import ExecutionInfo, get_runtime

from eoa.effects.intents import COMMITTED, Intent, IntentStore
from eoa.effects.key import StepFields, logical_step_key, step_fields
from eoa.services.ledger import Effect, args_hash

Send = Callable[[str, Mapping[str, Any], str], Effect]
"""`send(run_id, args, key)`: perform the call at the service; return the row it replied with."""

Call = Callable[[str, Mapping[str, Any]], int]
"""`call(run_id, args)`: the decorated tool; returns the effect id."""

AfterIntent = Callable[[str], None]
"""`after_intent(key)`: the hook at T1, after the intent's commit and before the request."""


@dataclass(frozen=True)
class Switches:
    """What a fix value turns on in the decorator (ADR 0007, Section 1, the table).

    The worker derives the three from `RunConfig.fix`; the decorator never probes a service to
    learn them. They are separate so that a test can build a combination no fix value gives.
    """

    intent_log: bool
    read_back: bool
    server_dedup: bool


class IntentMismatch(Exception):  # noqa: N818
    """A key the intent log knows was met with another run, tool or arguments.

    The name is the one ADR 0007 (Section 2) gives it, without an `Error` suffix.

    A key names one logical step, so the step decided something else on a later execution, or
    the key has a defect; neither may be answered with an effect. No call was made, and the
    row is as it was.
    """

    def __init__(self, key: str, differing: tuple[str, ...]) -> None:
        super().__init__(
            f"the intent of key {key} was recorded with another {', '.join(differing)}:"
            " no call is made"
        )
        self.key = key
        self.differing = differing


class UnknownOutcome(Exception):  # noqa: N818
    """Nothing tells whether the call of an `intended` intent was performed.

    The name is the one ADR 0007 (Section 3) gives it, without an `Error` suffix.

    No call was made, and the intent stays `intended`: a later execution of the step with the
    same key meets it again.
    """

    def __init__(self, key: str) -> None:
        super().__init__(
            f"the outcome of the call under key {key} is unknown: its intent is intended, and"
            " this worker can neither read the effect back nor send the call again safely"
        )
        self.key = key


class OutsideNodeError(LookupError):
    """A decorated tool was called where LangGraph runs no node: there is no execution."""


class CallCounter:
    """The call index of each call, per node execution (see the module docstring)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Per logical step: the execution the count belongs to, and the next index in it. The
        # `ExecutionInfo` is held, not its `id`, so that no later object can take its identity.
        self._counts: dict[StepFields, tuple[ExecutionInfo, int]] = {}

    def take(self, fields: StepFields) -> int:
        """The index of the call that enters now, in the execution LangGraph is running."""
        info = get_runtime().execution_info
        if info is None:
            raise OutsideNodeError(
                "a decorated tool was called outside a node execution: LangGraph gave no"
                " execution info to count the call in"
            )
        with self._lock:
            counted = self._counts.get(fields)
            index = counted[1] if counted is not None and counted[0] is info else 0
            self._counts[fields] = (info, index + 1)
        return index


class Effectful:
    """The decorator of a run's tools; one instance for all the tools of one worker.

    `store` is the intent log, needed exactly when `switches.intent_log` is on. `after_intent`
    is the test seam of T1 (ADR 0007, Section 6): `None` unless a test gives one.
    """

    def __init__(
        self,
        switches: Switches,
        store: IntentStore | None = None,
        *,
        after_intent: AfterIntent | None = None,
    ) -> None:
        if switches.intent_log and store is None:
            raise ValueError("the intent log is on: the decorator needs its store")
        if store is not None and not switches.intent_log:
            raise ValueError("the intent log is off: the decorator takes no store")
        self.switches = switches
        self.store = store
        self.after_intent = after_intent
        self._calls = CallCounter()

    def __call__(self, tool: str) -> Callable[[Send], Call]:
        """The decorator of the ledger tool `tool` (`payments.charge`, `email.send`)."""

        def decorate(send: Send) -> Call:
            def call(run_id: str, args: Mapping[str, Any]) -> int:
                return self._perform(tool, send, run_id, args)

            return call

        return decorate

    def _perform(self, tool: str, send: Send, run_id: str, args: Mapping[str, Any]) -> int:
        fields = step_fields(get_config())
        # The index is taken here, before the intent is read or written: a call that raises
        # below has used it.
        key = logical_step_key(*fields, self._calls.take(fields))
        if self.store is None:
            return send(run_id, args, key).effect_id
        hashed = args_hash(args)
        intent, written_now = self.store.intend(key, run_id, tool, hashed)
        differing = tuple(
            name
            for name, held, asked in (
                ("run_id", intent.run_id, run_id),
                ("tool", intent.tool, tool),
                ("args_hash", intent.args_hash, hashed),
            )
            if held != asked
        )
        if differing:
            raise IntentMismatch(key, differing)
        if written_now:
            if self.after_intent is not None:
                self.after_intent(key)
            # A send that fails raises here, unchanged: no transition, the intent stays intended.
            effect = send(run_id, args, key)
            self.store.commit(key, effect.to_json())
            return effect.effect_id
        if intent.state == COMMITTED:
            return _stored_effect_id(intent)
        return self._reconcile(intent)

    def _reconcile(self, intent: Intent) -> int:
        """An intent met `intended`: reconcile is ticket 4.4's; until then, `unknown`.

        Ticket 4.4 (#146) reads back when `switches.read_back` is on and resends with the key
        when `switches.server_dedup` is on or read-back answered with no row (ADR 0007,
        Section 3). Without those paths nothing here tells whether the effect happened, so no
        call is made under any value of the switches.
        """
        raise UnknownOutcome(intent.idempotency_key)


def _stored_effect_id(intent: Intent) -> int:
    """The `effect_id` of a committed intent's stored reply."""
    effect_id = None if intent.result is None else intent.result.get("effect_id")
    if isinstance(effect_id, bool) or not isinstance(effect_id, int):
        raise ValueError(
            f"the committed intent of key {intent.idempotency_key} holds no effect_id:"
            f" {effect_id!r}"
        )
    return effect_id
