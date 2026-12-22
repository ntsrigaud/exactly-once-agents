"""The worker: one process that runs one thread of W1 for one run (plan Section 4.2).

The thread is the run's `run_id`. The supervisor starts the worker as attempt 0 with the run's
input; a restarted worker (attempt 1, 2, ...) resumes the same thread (ticket 2.3, AC2):

- under `async` and `sync` with `graph.invoke(None, config)`'s input, `None`: LangGraph resumes
  from the last saved checkpoint and re-runs only what had not saved its writes (ADR 0002, F3);
- under `exit` with the original input again: a hard crash leaves no checkpoint, so `None` would
  raise `EmptyInputError` (ADR 0002, F4), and the run starts over on the same thread.

The run's stream drives the graph, so the crash points under `exit` see each node's result and
each super-step's checkpoint (`eoa.runtime.crashpoints`).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import StreamMode

from eoa.model.scripted import ScriptedChatModel
from eoa.runtime.crashpoints import CrashPoints, CrashPointSaver, Die, Placement, crash
from eoa.services.client import ServiceClient
from eoa.services.contract import WORKER_CRASH_POINTS, RunConfig, service_url
from eoa.workloads import w1

# The run's input: what W1's scripted model charges and whom it emails.
AMOUNT_CENTS = 1250
EMAIL = "customer@example.test"
STREAM_MODES: list[StreamMode] = ["tasks", "checkpoints"]


def graph_input(config: RunConfig) -> w1.State:
    """The original input of the run's thread."""
    return {"run_id": config.run_id, "amount_cents": AMOUNT_CENTS, "email": EMAIL}


def resume_mode(config: RunConfig, attempt: int) -> str:
    """How attempt `attempt` enters the thread: `start`, `resubmit` or `invoke_none`."""
    if attempt < 0:
        raise ValueError(f"attempt {attempt!r} must be at least 0")
    if attempt == 0:
        return "start"
    return "resubmit" if config.durability == "exit" else "invoke_none"


def resume_input(config: RunConfig, attempt: int) -> w1.State | None:
    """The input attempt `attempt` passes to the graph: the original one, or `None`."""
    return None if resume_mode(config, attempt) == "invoke_none" else graph_input(config)


def run(
    config: RunConfig, attempt: int, saver: CrashPointSaver, tools: w1.Tools, *, die: Die = crash
) -> dict[str, Any]:
    """Run (or resume) the run's thread of W1 to its end; return the final state.

    Attempt 0 is armed with the run's worker crash point, if it has one, and dies there.
    """
    fault = config.fault if config.fault in WORKER_CRASH_POINTS else "none"
    points = CrashPoints(fault, config.occurrence, armed=attempt == 0, die=die)
    placement = Placement(points, config.durability)
    saver.placement = placement
    model = ScriptedChatModel(script=w1.script(AMOUNT_CENTS, EMAIL), seed=config.seed)
    graph = w1.build(model, tools, crashpoint=placement.node_hook).compile(checkpointer=saver)
    thread: RunnableConfig = {"configurable": {"thread_id": config.run_id}}
    for mode, payload in graph.stream(
        resume_input(config, attempt),
        thread,
        durability=config.durability,
        stream_mode=STREAM_MODES,
    ):
        placement.observe(mode, payload)
    return dict(graph.get_state(thread).values)


def http_tools(payments: ServiceClient, email: ServiceClient) -> w1.Tools:
    """W1's tools bound to the payments and email services (ADR 0005, Section 2)."""

    def charge(run_id: str, amount_cents: int) -> int:
        return payments.call(run_id, {"amount_cents": amount_cents}).effect_id

    def notify(run_id: str, to: str, subject: str, body: str) -> int:
        return email.call(run_id, {"to": to, "subject": subject, "body": body}).effect_id

    return w1.Tools(charge=charge, notify=notify)


def main(argv: Sequence[str]) -> int:
    """`python -m eoa.runtime.worker <run config JSON> <attempt>`: run the attempt to its end.

    It prints the final state's summary as one JSON line and exits 0; at its crash point it
    dies by SIGKILL; any error exits non-zero. The supervisor restarts it either way.
    """
    if len(argv) != 2:
        print("usage: python -m eoa.runtime.worker <run config JSON> <attempt>", file=sys.stderr)
        return 64
    config = RunConfig.from_json(json.loads(argv[0]))
    attempt = int(argv[1])
    env = os.environ
    dsn = env.get("EOA_PG_DSN")
    if not dsn:
        print("worker: EOA_PG_DSN must name the checkpointer's Postgres database", file=sys.stderr)
        return 64
    # psycopg needs libpq: imported only to run, so the unit tests load this module without it.
    from eoa.runtime.postgres import open_saver

    with (
        ServiceClient(service_url("payments", env)) as payments,
        ServiceClient(service_url("email", env)) as email,
        open_saver(dsn) as saver,
    ):
        final = run(config, attempt, saver, http_tools(payments, email))
    print(
        json.dumps(
            {
                "run_id": final.get("run_id"),
                "attempt": attempt,
                "resume": resume_mode(config, attempt),
                "done": final.get("done"),
                "charge_id": final.get("charge_id"),
                "email_id": final.get("email_id"),
            }
        )
    )
    return 0 if final.get("done") is True else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
