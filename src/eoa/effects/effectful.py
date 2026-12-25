"""The effectful decorator: each tool call under its logical-step key (ADR 0007, Sections 1 to 3).

`Effectful(switches, store)(tool, read_back)(send)` wraps `send`, the function that performs
one call of the ledger tool `tool` at its service (`ServiceClient.call`), and returns the tool
as the workload calls it: `call(run_id, args)`, which returns the effect id. `read_back` reads
the run's ledger rows of a key at the same service (`ServiceClient.read_back`); a tool needs it
when the intent log and read-back are both on. The worker wraps the tools where it binds them
(`eoa.runtime.worker`); the workload is not edited.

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
4. The row existed and is `intended`: reconcile, below.

**Reconcile** (ADR 0007, Section 3) is what the decorator does when it meets its own intent in
state `intended`: an earlier execution of the step recorded the call and no reply. It happens
in the same worker after a lost reply, where `TOOL_RETRY` executes the node again, and in a
restarted worker after a crash or an error between the two transitions. Its steps, in order:

1. **Read back, when read-back is on.** One row or more: the effect happened. The oldest row,
   the first of the reply, is the result. When its `args_hash` is not the intent's,
   `IntentMismatch`; otherwise the intent is marked `committed` with that row and the tool is
   not called. An HTTP 404 means the service does not serve read-back for the run: read-back
   is then not available, as if it were off.
2. **Send with the same key, when the server deduplicates, or when read-back answered with no
   row.** With server dedup on the service performs a key once, so the resend is safe whatever
   read-back said or whether it was asked. With server dedup off, an empty answer is taken as
   "no effect, now or later", and the call is sent with the key as a first call is. The reply
   marks the intent `committed`.
3. **`unknown`, when neither is available.** `UnknownOutcome`: no call, and the intent stays
   `intended`.

A failure inside reconcile (a connection error, a timeout, an HTTP error status other than
that 404) is raised unchanged and leaves the intent `intended`: the next execution of the step
with that key reconciles again. `after_intent` is not called: a step executed again never
crosses T1.

**The limit of read-back alone** (fix `client`; ADR 0007, Section 3, What `client` rests on).
In step 2 without server dedup, "no row now" does not hold for a request that is still in
flight when read-back answers, such as the first request after the client's own timeout: the
call is then sent again, and the ledger holds a second row for the key once the first request
commits. Nothing the client can read tells the two cases apart. Server dedup closes it (fix
`both`): the service performs the key once.

**With the intent log off** the call is sent with its key and nothing is stored: a step
executed again sends the call again with the same key (fix `server`). There is no reconcile.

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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from langgraph.config import get_config
from langgraph.runtime import ExecutionInfo, get_runtime

from eoa.effects.intents import COMMITTED, Intent, IntentStore
from eoa.effects.key import StepFields, logical_step_key, step_fields
from eoa.services.ledger import Effect, args_hash

Send = Callable[[str, Mapping[str, Any], str], Effect]
"""`send(run_id, args, key)`: perform the call at the service; return the row it replied with."""

Call = Callable[[str, Mapping[str, Any]], int]
"""`call(run_id, args)`: the decorated tool; returns the effect id."""

ReadBack = Callable[[str, str], Sequence[Effect]]
"""`read_back(run_id, key)`: the run's ledger rows of the key at the service, oldest first.

It raises `httpx.HTTPStatusError` with status `READ_BACK_OFF_STATUS` when the service does not
serve read-back for the run, and any other error of the request unchanged.
"""

AfterIntent = Callable[[str], None]
"""`after_intent(key)`: the hook at T1, after the intent's commit and before the request."""

# The status of `GET /effects` for a run whose read-back is off (ADR 0007, Section 3, step 1).
READ_BACK_OFF_STATUS = 404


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

    Reconcile raises it too (Section 3, step 1), with `read_back` set, when the ledger row it
    read back for the key has another `args_hash` than the intent: the effect the ledger
    holds under the key is not the call the intent records.
    """

    def __init__(self, key: str, differing: tuple[str, ...], *, read_back: bool = False) -> None:
        names = ", ".join(differing)
        super().__init__(
            f"the ledger row read back for key {key} has another {names} than its intent:"
            " no call is made"
            if read_back
            else f"the intent of key {key} was recorded with another {names}: no call is made"
        )
        self.key = key
        self.differing = differing
        self.read_back = read_back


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

    def __call__(self, tool: str, read_back: ReadBack | None = None) -> Callable[[Send], Call]:
        """The decorator of the ledger tool `tool` (`payments.charge`, `email.send`).

        `read_back` reads the tool's ledger at its service. Reconcile asks it, so a tool needs
        it exactly when the intent log and read-back are both on; otherwise it is never asked.
        """
        if self.switches.intent_log and self.switches.read_back and read_back is None:
            raise ValueError(f"read-back is on: the tool {tool} needs its read_back")
        # What reconcile asks: nothing with read-back off, whatever the caller gave.
        asked = read_back if self.switches.read_back else None

        def decorate(send: Send) -> Call:
            def call(run_id: str, args: Mapping[str, Any]) -> int:
                return self._perform(tool, send, asked, run_id, args)

            return call

        return decorate

    def _perform(
        self,
        tool: str,
        send: Send,
        read_back: ReadBack | None,
        run_id: str,
        args: Mapping[str, Any],
    ) -> int:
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
        return self._reconcile(self.store, intent, send, read_back, args)

    def _reconcile(
        self,
        store: IntentStore,
        intent: Intent,
        send: Send,
        read_back: ReadBack | None,
        args: Mapping[str, Any],
    ) -> int:
        """An intent met `intended`: the three steps of ADR 0007, Section 3, in their order.

        `intent` agrees with the call in `run_id`, `tool` and `args_hash` (`_perform` checked).
        `read_back` is `None` exactly when read-back is off (`__call__`). Whatever raises here,
        of read-back, of the send or of the store, is raised unchanged, and no transition was
        made: the intent stays `intended`.
        """
        key = intent.idempotency_key
        no_row = False
        if read_back is not None:
            rows = _read_back(read_back, intent.run_id, key)
            if rows:
                oldest = rows[0]
                if oldest.args_hash != intent.args_hash:
                    raise IntentMismatch(key, ("args_hash",), read_back=True)
                store.commit(key, oldest.to_json())
                return oldest.effect_id
            # `None`: read-back is not available. An empty answer: the ledger holds no row.
            no_row = rows is not None
        if self.switches.server_dedup or no_row:
            effect = send(intent.run_id, args, key)
            store.commit(key, effect.to_json())
            return effect.effect_id
        raise UnknownOutcome(key)


def _read_back(read_back: ReadBack, run_id: str, key: str) -> Sequence[Effect] | None:
    """The run's ledger rows of `key`, oldest first; `None` when read-back is not available.

    Not available: the service answered `READ_BACK_OFF_STATUS`. Any other error is raised.
    """
    try:
        return read_back(run_id, key)
    except httpx.HTTPStatusError as error:
        if error.response.status_code == READ_BACK_OFF_STATUS:
            return None
        raise


def _stored_effect_id(intent: Intent) -> int:
    """The `effect_id` of a committed intent's stored reply."""
    effect_id = None if intent.result is None else intent.result.get("effect_id")
    if isinstance(effect_id, bool) or not isinstance(effect_id, int):
        raise ValueError(
            f"the committed intent of key {intent.idempotency_key} holds no effect_id:"
            f" {effect_id!r}"
        )
    return effect_id
