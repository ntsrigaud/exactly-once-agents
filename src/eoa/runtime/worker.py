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

from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import StreamMode

from eoa.model.scripted import ScriptedChatModel
from eoa.runtime.crashpoints import CrashPoints, CrashPointSaver, Die, Placement, crash
from eoa.services.contract import WORKER_CRASH_POINTS, RunConfig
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


def run(config: RunConfig, attempt: int, saver: CrashPointSaver, tools: w1.Tools, *,
        die: Die = crash) -> dict[str, Any]:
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
    for mode, payload in graph.stream(resume_input(config, attempt), thread,
                                      durability=config.durability, stream_mode=STREAM_MODES):
        placement.observe(mode, payload)
    return dict(graph.get_state(thread).values)
