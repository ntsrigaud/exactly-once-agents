"""The worker: one process that runs one thread of W1 for one run (plan Section 4.2).

The thread is the run's `run_id`. The supervisor starts the worker as attempt 0 with the run's
input. A restarted worker (attempt 1, 2, ...) enters the same thread by the re-submission rule
of ADR 0007 (Section 3), which is one rule whatever the durability and whatever the fix value.
Before it calls the graph, it asks the checkpointer it holds whether the thread holds a
checkpoint, `saver.get_tuple(thread) is None`:

- the thread holds a checkpoint: the worker calls the graph with no input, `None`. LangGraph
  resumes from that checkpoint and executes again only what had not saved its writes, at the
  same step (ADR 0002, F3). A finished thread executes nothing.
- the thread holds none: the worker submits the run's input again, since `None` would raise
  `EmptyInputError` (ADR 0002, F4). The graph runs from its first node, at the steps of a
  first execution.

What that gives under each durability. Under `async` and `sync` a checkpoint is saved while the
run goes, so a restarted worker resumes, unless the worker before it died before any save
ended. Under `exit` nothing is saved until the run ends: after a SIGKILL the thread is empty
and the input is submitted again, and after a worker that ended by an error the thread holds
the checkpoint the exit-time save left, so the worker resumes at the failed node and does not
submit the input, which would run the graph again at later steps, with other keys.

The run's stream drives the graph, so the crash points under `exit` see each node's result and
each super-step's checkpoint (`eoa.runtime.crashpoints`).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import StreamMode

from eoa.effects import AfterIntent, Effectful, IntentStore, Switches
from eoa.model.scripted import ScriptedChatModel
from eoa.runtime.crashpoints import CrashPoints, CrashPointSaver, Die, Placement, crash
from eoa.services.client import ServiceClient
from eoa.services.contract import FIXES, TOOLS, WORKER_CRASH_POINTS, RunConfig, service_url
from eoa.services.ledger import Effect
from eoa.workloads import w1

# The input of a run whose `RunConfig` carries none, which is every run of the matrix: what
# W1's scripted model charges and whom it emails.
AMOUNT_CENTS = 1250
EMAIL = "customer@example.test"
STREAM_MODES: list[StreamMode] = ["tasks", "checkpoints"]


def run_input(config: RunConfig) -> tuple[int, str]:
    """The amount in cents and the recipient of the run: its own input, or the two constants.

    A `RunConfig` carries both fields or neither (ADR 0005, amended 2026-12-26), and the
    supervisor gives every attempt of a run the same one. So every attempt builds the same
    script and submits the same input, and a call sent again goes out under its key with the
    arguments it had: a key does not hold them, and other arguments would be refused.
    """
    if config.amount_cents is None or config.recipient is None:
        return AMOUNT_CENTS, EMAIL
    return config.amount_cents, config.recipient


def graph_input(config: RunConfig) -> w1.State:
    """The original input of the run's thread."""
    amount_cents, recipient = run_input(config)
    return {"run_id": config.run_id, "amount_cents": amount_cents, "email": recipient}


def thread_config(run_id: str) -> RunnableConfig:
    """The config the worker gives the graph: the thread is the run's `run_id`."""
    return {"configurable": {"thread_id": run_id}}


def holds_checkpoint(saver: BaseCheckpointSaver[str], run_id: str) -> bool:
    """Whether the run's thread holds a checkpoint: the test of the re-submission rule.

    `get_tuple` returns the thread's latest checkpoint, or `None` for a thread that holds none
    (ADR 0007, Section 3, The test).
    """
    return saver.get_tuple(thread_config(run_id)) is not None


def resume_mode(attempt: int, held: bool) -> str:
    """How attempt `attempt` enters the thread: `start`, `resubmit` or `invoke_none`.

    Attempt 0 submits the input (`start`). A later attempt calls the graph with `None` when
    the thread holds a checkpoint, `held` (`invoke_none`), and submits the input again when it
    holds none (`resubmit`). The durability is no part of it.
    """
    if attempt < 0:
        raise ValueError(f"attempt {attempt!r} must be at least 0")
    if attempt == 0:
        return "start"
    return "invoke_none" if held else "resubmit"


def resume_input(config: RunConfig, mode: str) -> w1.State | None:
    """The input an attempt that enters the thread by `mode` passes to the graph."""
    if mode == "invoke_none":
        return None
    if mode in ("start", "resubmit"):
        return graph_input(config)
    raise ValueError(f"resume mode {mode!r} is not start, resubmit or invoke_none")


@dataclass(frozen=True)
class Attempt:
    """What one attempt did: how it entered the thread, and the thread's final state."""

    resume: str
    state: dict[str, Any]


def run_attempt(
    config: RunConfig, attempt: int, saver: CrashPointSaver, tools: w1.Tools, *, die: Die = crash
) -> Attempt:
    """Run (or resume) the run's thread of W1 to its end, by the re-submission rule.

    Attempt 0 is armed with the run's worker crash point, if it has one, and dies there. A
    later attempt asks `saver` what the thread holds before it calls the graph; attempt 0
    asks nothing.
    """
    held = attempt > 0 and holds_checkpoint(saver, config.run_id)
    mode = resume_mode(attempt, held)
    fault = config.fault if config.fault in WORKER_CRASH_POINTS else "none"
    points = CrashPoints(fault, config.occurrence, armed=attempt == 0, die=die)
    placement = Placement(points, config.durability)
    saver.placement = placement
    # The one model of the worker, with or without an input: the scripted one (ADR 0006).
    model = ScriptedChatModel(script=w1.script(*run_input(config)), seed=config.seed)
    graph = w1.build(model, tools, crashpoint=placement.node_hook).compile(checkpointer=saver)
    thread = thread_config(config.run_id)
    for stream_mode, payload in graph.stream(
        resume_input(config, mode),
        thread,
        durability=config.durability,
        stream_mode=STREAM_MODES,
    ):
        placement.observe(stream_mode, payload)
    return Attempt(mode, dict(graph.get_state(thread).values))


def run(
    config: RunConfig, attempt: int, saver: CrashPointSaver, tools: w1.Tools, *, die: Die = crash
) -> dict[str, Any]:
    """`run_attempt`, for a caller that wants the final state only."""
    return run_attempt(config, attempt, saver, tools, die=die).state


def http_tools(payments: ServiceClient, email: ServiceClient) -> w1.Tools:
    """W1's tools bound to the payments and email services (ADR 0005, Section 2).

    The binding of v0.1.0, and of fix `none`: no key, no decorator.
    """

    def charge(run_id: str, amount_cents: int) -> int:
        return payments.call(run_id, {"amount_cents": amount_cents}).effect_id

    def notify(run_id: str, to: str, subject: str, body: str) -> int:
        return email.call(run_id, {"to": to, "subject": subject, "body": body}).effect_id

    return w1.Tools(charge=charge, notify=notify)


def switches_of(fix: str) -> Switches:
    """What fix value `fix` turns on in the decorator (ADR 0007, Section 1, the table).

    `none` has no switches: its tools are not decorated at all (`http_tools`).
    """
    if fix not in FIXES or fix == "none":
        raise ValueError(f"fix {fix!r} is not one of {FIXES[1:]}: only they decorate the tools")
    return Switches(
        intent_log=fix in ("client", "both"),
        read_back=fix in ("client", "both"),
        server_dedup=fix in ("server", "both"),
    )


def keyed_tools(payments: ServiceClient, email: ServiceClient, effectful: Effectful) -> w1.Tools:
    """W1's tools bound to the two services through the decorator: every call has its key.

    The arguments are the mappings `http_tools` sends; the decorator adds the key, and the
    intent when its log is on. Each tool is given the read-back of its own service
    (`GET /effects`), which the decorator asks only when a call reconciles an intent left
    `intended` and read-back is on (ADR 0007, Section 3).
    """

    def charges_of(run_id: str, key: str) -> list[Effect]:
        return payments.read_back(run_id, key)

    def sends_of(run_id: str, key: str) -> list[Effect]:
        return email.read_back(run_id, key)

    charge_call = effectful(TOOLS["payments"], charges_of)(payments.call)
    send_call = effectful(TOOLS["email"], sends_of)(email.call)

    def charge(run_id: str, amount_cents: int) -> int:
        return charge_call(run_id, {"amount_cents": amount_cents})

    def notify(run_id: str, to: str, subject: str, body: str) -> int:
        return send_call(run_id, {"to": to, "subject": subject, "body": body})

    return w1.Tools(charge=charge, notify=notify)


def bind_tools(
    config: RunConfig,
    payments: ServiceClient,
    email: ServiceClient,
    intents: IntentStore | None = None,
    *,
    after_intent: AfterIntent | None = None,
) -> w1.Tools:
    """The tools of the run, bound as its fix value says (ADR 0007, Section 1).

    With fix `none` they are exactly those of v0.1.0, and `intents` is not used. With `server`
    every call carries its key and no intent is written. With `client` and `both` every call
    also has its intent in `intents`, which is then required, and a call that meets its
    intent `intended` reconciles (ADR 0007, Section 3). `after_intent` is the test seam
    of T1 (ADR 0007, Section 6), handed to the decorator: `main` gives none, so no run of the
    matrix can die there.
    """
    if config.fix == "none":
        return http_tools(payments, email)
    switches = switches_of(config.fix)
    if not switches.intent_log:
        return keyed_tools(payments, email, Effectful(switches, after_intent=after_intent))
    if intents is None:
        raise ValueError(f"fix {config.fix!r} turns the intent log on: the tools need its store")
    return keyed_tools(payments, email, Effectful(switches, intents, after_intent=after_intent))


Connect = Callable[[str], ServiceClient]
"""`connect(base_url)`: the client of the service at `base_url`, a context manager."""
Bind = Callable[[RunConfig, ServiceClient, ServiceClient, IntentStore | None], w1.Tools]
"""`bind(config, payments, email, intents)`: the run's tools, as `bind_tools` gives them."""


def run_wired(
    config: RunConfig,
    attempt: int,
    env: Mapping[str, str],
    *,
    connect: Connect | None = None,
    intent_log: bool | None = None,
    bind: Bind | None = None,
) -> int:
    """Run the attempt to its end on the services and the Postgres `env` names: `main`'s wiring.

    It opens the two service clients, the checkpointer and, when the log is on, the intent
    log, binds the tools, runs the attempt (`run_attempt`), prints the final state's summary
    as one JSON line and returns the exit status: 0 for a run that is done, 1 otherwise, 64
    without `EOA_PG_DSN`.

    `main` gives none of the three keyword arguments, and so runs what it always ran: each
    client is `ServiceClient(base_url)`, the intent log is opened when the run's fix value
    turns it on, and the tools are `bind_tools(config, payments, email, intents)`. They are
    for a test's worker, which is then this wiring and not a copy of it: `connect` opens a
    client another way (a shorter timeout), `intent_log` says whether the intent log is opened
    whatever the fix value, and `bind` binds the tools (switches no fix value gives, the
    `after_intent` hook). No run of the matrix reaches them.
    """
    dsn = env.get("EOA_PG_DSN")
    if not dsn:
        print("worker: EOA_PG_DSN must name the checkpointer's Postgres database", file=sys.stderr)
        return 64
    # psycopg needs libpq: imported only to run, so the unit tests load this module without it.
    from eoa.runtime.postgres import open_intents, open_saver

    connect = connect or ServiceClient
    with (
        connect(service_url("payments", env)) as payments,
        connect(service_url("email", env)) as email,
        open_saver(dsn) as saver,
        contextlib.ExitStack() as opened,
    ):
        # The intent table is reached only by a run whose fix value turns the log on: a `none`
        # or `server` run neither reads nor writes it.
        logged = config.fix != "none" and switches_of(config.fix).intent_log
        if intent_log is not None:
            logged = intent_log
        intents = opened.enter_context(open_intents(dsn)) if logged else None
        # No `after_intent` from `main`: the hook is a test's (ADR 0007, Section 6).
        if bind is None:
            tools = bind_tools(config, payments, email, intents)
        else:
            tools = bind(config, payments, email, intents)
        done = run_attempt(config, attempt, saver, tools)
    final = done.state
    print(
        json.dumps(
            {
                "run_id": final.get("run_id"),
                "attempt": attempt,
                # The mode this attempt used, as it decided it (ADR 0007, Section 3).
                "resume": done.resume,
                "done": final.get("done"),
                "charge_id": final.get("charge_id"),
                "email_id": final.get("email_id"),
            }
        )
    )
    return 0 if final.get("done") is True else 1


def main(argv: Sequence[str]) -> int:
    """`python -m eoa.runtime.worker <run config JSON> <attempt>`: run the attempt to its end.

    It prints the final state's summary as one JSON line and exits 0; at its crash point it
    dies by SIGKILL; any error exits non-zero. The supervisor restarts it either way. The
    run config is the whole `RunConfig`, its input included when it has one; the summary
    names neither the amount nor the recipient.
    """
    if len(argv) != 2:
        print("usage: python -m eoa.runtime.worker <run config JSON> <attempt>", file=sys.stderr)
        return 64
    config = RunConfig.from_json(json.loads(argv[0]))
    attempt = int(argv[1])
    return run_wired(config, attempt, os.environ)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
