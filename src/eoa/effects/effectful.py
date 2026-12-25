"""The effectful decorator: each tool call under its logical-step key (ADR 0007, Section 1).

`Effectful(switches)(tool)(send)` wraps `send`, the function that performs one call of the
ledger tool `tool` at its service (`ServiceClient.call`), and returns the tool as the workload
calls it: `call(run_id, args)`, which returns the effect id. The worker wraps the tools where it
binds them (`eoa.runtime.worker`); the workload is not edited.

For each call the decorator computes the key of ADR 0002 from the config of the node that makes
the call and from the call's index in that node execution, and sends the call with that key.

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

from eoa.effects.key import StepFields, logical_step_key, step_fields
from eoa.services.ledger import Effect

Send = Callable[[str, Mapping[str, Any], str], Effect]
"""`send(run_id, args, key)`: perform the call at the service; return the row it replied with."""

Call = Callable[[str, Mapping[str, Any]], int]
"""`call(run_id, args)`: the decorated tool; returns the effect id."""


@dataclass(frozen=True)
class Switches:
    """What a fix value turns on in the decorator (ADR 0007, Section 1, the table).

    The worker derives the three from `RunConfig.fix`; the decorator never probes a service to
    learn them. They are separate so that a test can build a combination no fix value gives.
    """

    intent_log: bool
    read_back: bool
    server_dedup: bool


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
    """The decorator of a run's tools; one instance for all the tools of one worker."""

    def __init__(self, switches: Switches) -> None:
        self.switches = switches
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
        key = logical_step_key(*fields, self._calls.take(fields))
        return send(run_id, args, key).effect_id
