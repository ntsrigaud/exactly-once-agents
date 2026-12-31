"""The benchmark of the fix's per-call overhead (ticket 4c.1, #16; plan Sections 3.2 and 4.5).

`python -m eoa.harness.bench` (the entrypoint's `bench` role) times `payments.charge` calls on
the running stack of the launcher, for each fix value `none`, `client`, `server` and `both`:
`REPETITIONS` repetitions of `CALLS` calls, with no fault. It writes, under
`<root>/experiments/bench/<prefix>/`:

- `versions.json`: what a run's holds (`eoa.harness.run.versions`): the image's versions, the
  launcher, the host, its architecture and kernel, the commit and the image id;
- `times.csv`: the raw per-call times, one row per call (`TIMES_COLUMNS`);
- `method.json`: the percentile method, by its name and its definition, the counts, the clock
  and the order the blocks were run in (`order`: per repetition, its fix values as run);
- `bench.csv`: one row per fix value and architecture, with the count of calls and the p50 and
  p99 of the per-call time in milliseconds (`CSV_COLUMNS`). An architecture is never pooled
  with another: one benchmark runs on one host, and its rows carry that host's architecture.

**What is timed.** One call of the tool as the worker binds it: `worker.bind_tools(config,
payments, email, intents)`, which is the plain HTTP call for `none` and the `Effectful`
decorator around it for the others, with the Postgres intent log under `client` and `both`.
The clock (`time.perf_counter_ns`) is read just before and just after `tools.charge(...)` and
nothing else is inside: not the node, not the checkpoint. Before a repetition the services are
given the variants a run of its fix value gives them (`RunConfig.service_variants`), so `dedup`
and `readback` are on exactly as in such a run.

**The order.** A block is one repetition of one fix value, `calls` calls. The blocks are
interleaved by repetition (`schedule`): repetition r runs its four blocks, in the order of
`FIXES` rotated left by r, and only then does repetition r + 1 start. So a drift over the
benchmark (a cache that warms, tables that grow, another job on the machine) falls on every
fix value and not on the ones a fixed order would run last. With 5 repetitions the orders are
`none client server both`, `client server both none`, `server both none client`,
`both none client server` and again `none client server both`: over them, each fix value has
one of the four positions twice and each of the three others once, so the rotation is even only
for a multiple of four repetitions. The order is deterministic, and the one that was run is
written to `method.json` and printed. What the order does not even out: the ledger and the
checkpoint tables grow with every block, but a service's dedup table grows only under `server`
and `both`, and the intent log only under `client` and `both`, so a later block of those fix
values meets a larger table of its own; that growth is part of what the fix costs here and is
in their rows. `times.csv` keeps the repetition and the call of every time, so it can be seen.

**Where a call is made.** The decorator computes a call's key from the node execution that
makes it, and raises `OutsideNodeError` anywhere else (`eoa.effects.effectful`). So a
repetition is one thread of a compiled graph on the run's checkpointer, whose one node,
`charge`, makes one call per execution and is executed `calls` times, each in a super-step of
its own: W1's own shape, one tool call per node execution. The call index is therefore 0 in
every execution and the key of the n-th call differs from every other's in its `step`, n. Each
repetition of each fix value is a run of its own (`bench_config`): its `run_id` is its thread,
so its keys differ from every other repetition's in their `thread_id`, and its ledger rows are
its own. The durability is `sync`: a checkpoint is saved before the next super-step starts,
so no save runs beside a timed call. The node has no retry policy: a call that fails fails
the benchmark.

**Every timed call had its effect.** After a repetition the run's ledger rows are read and
checked (`check_charges`): as many `payments.charge` rows as calls, no other row, and for the
three fix values that send a key, as many distinct keys as calls. Otherwise the benchmark
fails.

**No result that only looks complete.** The prefix's directory is made first and is used
once: one that exists already is refused. `times.csv` and `bench.csv` are written only after
every repetition of every fix value was made and checked, `bench.csv` last and by a rename, so
a directory that holds a `bench.csv` holds a whole benchmark.

Exit status: 0 on success; 1 when the measurement failed (`BenchError`: a call that failed, a
ledger that does not hold the calls); 2 when the benchmark could not be carried out
(`HarnessError`: a wrong argument, a prefix used already, a missing `EOA_GIT_SHA`,
`EOA_IMAGE_ID`, `EOA_LAUNCHER` or address of the stack, a file that cannot be written); 70 on
any other exception, with its traceback.

The percentile is the nearest rank (`percentile`): the reported p50 and p99 are times that
were measured, never an interpolation between two.

This module imports no psycopg when it loads: `live_repeat` reaches Postgres through
`eoa.runtime.postgres` and `eoa.harness.stack.read_ledger`, imported or called when it runs.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import math
import os
import sys
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO, TypedDict

import httpx
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from eoa.harness import HarnessError
from eoa.harness.run import IMAGE_VERSIONS, versions
from eoa.harness.stack import read_ledger
from eoa.runtime import worker
from eoa.services.client import ServiceClient
from eoa.services.contract import FIXES, SERVICES, TOOLS, RunConfig, check_run_id, service_url
from eoa.services.ledger import Effect
from eoa.workloads import w1

# Plan Section 4.5: 5 seeds of 200 tool calls per configuration.
CALLS = 200
REPETITIONS = 5
DURABILITY = "sync"
AMOUNT_CENTS = 1250
TOOL = TOOLS["payments"]

METHOD = "nearest-rank"
METHOD_DEFINITION = (
    "the value at rank ceil(percent / 100 * n) of the n times sorted in increasing order,"
    " ranks counted from 1: a time that was measured, never an interpolation"
)
PERCENTILES = (50, 99)

BENCH_ROOT = "experiments/bench"
HARNESS_ROOT = "/tmp/eoa-harness"
CSV_COLUMNS = ("fix", "arch", "count", "p50_ms", "p99_ms")
TIMES_COLUMNS = ("fix", "arch", "repetition", "call", "ms")
FILES = ("versions.json", "times.csv", "method.json", "bench.csv")

# A super-step per call, and the input's: the margin is for LangGraph's own count of them.
RECURSION_MARGIN = 10

EXIT_FAILED = 1
EXIT_REFUSED = 2
EXIT_INTERNAL = 70

Repeat = Callable[[RunConfig, int], tuple[Sequence[float], Sequence[Effect]]]
"""`repeat(config, calls)`: make one repetition on the stack; its per-call times in
milliseconds, in call order, and the run's rows of both ledgers once it ended."""


class BenchError(HarnessError):
    """A measurement that failed: a call that failed, or a ledger that does not hold the calls."""


class State(TypedDict, total=False):
    """The state of a repetition's thread: the run's input, and the calls made so far."""

    run_id: str
    amount_cents: int
    made: int


def percentile(durations: Sequence[float], percent: float) -> float:
    """The `percent`-th percentile of `durations` by the nearest rank (`METHOD_DEFINITION`).

    An empty list has no percentile: `ValueError`. So has a `percent` outside (0, 100].
    """
    if not durations:
        raise ValueError("an empty list of durations has no percentile")
    if not 0 < percent <= 100:
        raise ValueError(f"percent {percent!r} must be above 0 and at most 100")
    ordered = sorted(durations)
    return ordered[math.ceil(percent / 100 * len(ordered)) - 1]


ORDER_DEFINITION = (
    "repetition r runs one block of calls per fix value, in the order of the fix values"
    " rotated left by r, before repetition r + 1 starts; order[r] is that order as it was run"
)


def schedule(repetitions: int) -> list[tuple[int, str]]:
    """The blocks of a benchmark of `repetitions` repetitions, in the order they are run.

    A block is `(repetition, fix)`. Repetition r is the fix values of `FIXES` rotated left by
    r, so the blocks of a fix value are spread over the benchmark and its position within a
    repetition changes from one repetition to the next (see the module docstring).
    """
    return [
        (repetition, FIXES[(repetition + position) % len(FIXES)])
        for repetition in range(repetitions)
        for position in range(len(FIXES))
    ]


def bench_config(prefix: str, fix: str, repetition: int) -> RunConfig:
    """The run that repetition `repetition` of fix value `fix` is: no fault, a thread of its own."""
    return RunConfig.from_json(
        {
            "run_id": f"{prefix}-bench-{fix}-r{repetition}",
            "durability": DURABILITY,
            "fault": "none",
            "fix": fix,
            "seed": repetition,
        }
    )


def measure(
    config: RunConfig,
    calls: int,
    saver: BaseCheckpointSaver[str],
    tools: w1.Tools,
    *,
    clock: Callable[[], int] = time.perf_counter_ns,
) -> list[float]:
    """Make `calls` calls of `tools.charge` on the run's thread; each call's time, in ms.

    One call per execution of the node `charge`, each execution in its own super-step (see the
    module docstring). `clock` gives nanoseconds. An error of a call is raised unchanged.
    """
    if calls < 1:
        raise ValueError(f"calls {calls!r} must be at least 1")
    times_ns: list[int] = []

    def charge(state: State) -> State:
        started = clock()
        tools.charge(state["run_id"], state["amount_cents"])
        times_ns.append(clock() - started)
        return {"made": state["made"] + 1}

    def then(state: State) -> str:
        return "charge" if state["made"] < calls else END

    builder = StateGraph(State)
    builder.add_node("charge", charge)
    builder.add_edge(START, "charge")
    builder.add_conditional_edges("charge", then, ["charge", END])
    graph = builder.compile(checkpointer=saver)
    graph.invoke(
        {"run_id": config.run_id, "amount_cents": AMOUNT_CENTS, "made": 0},
        {
            "configurable": {"thread_id": config.run_id},
            "recursion_limit": calls + RECURSION_MARGIN,
        },
        durability=config.durability,
    )
    return [ns / 1_000_000 for ns in times_ns]


def check_charges(config: RunConfig, calls: int, effects: Sequence[Effect]) -> None:
    """Fail unless `effects`, the run's ledger rows, are `calls` charges, each with its own key.

    With fix `none` no key is sent, so every row's key is NULL; with the other three every row
    has a key and no two rows share one.
    """
    run = f"run {config.run_id} (fix {config.fix})"
    others = sorted({effect.tool for effect in effects if effect.tool != TOOL})
    if others:
        raise BenchError(f"{run}: the ledgers hold rows of {', '.join(others)}, not only {TOOL}")
    if len(effects) != calls:
        raise BenchError(
            f"{run}: the ledger holds {len(effects)} charges, not the {calls} calls that were"
            " timed: a timed call is one that had its effect, once"
        )
    keys = [effect.idempotency_key for effect in effects if effect.idempotency_key is not None]
    if config.fix == "none":
        if keys:
            raise BenchError(f"{run}: {len(keys)} charges carry a key, and fix none sends no key")
        return
    if len(keys) != calls:
        raise BenchError(f"{run}: {calls - len(keys)} charges are without a key")
    if len(set(keys)) != calls:
        raise BenchError(
            f"{run}: the {calls} charges are under {len(set(keys))} keys: each call has its own"
        )


def live_repeat(env: Mapping[str, str]) -> Repeat:
    """A `Repeat` on the running stack of the launcher whose environment `env` is.

    Each repetition opens what a worker opens, as `worker.run_wired` does: the two service
    clients, the checkpointer and, when the fix value turns the log on, the intent log. The
    variants are then set through those same two clients (`ServiceClient.set_variants`, a
    `PUT`), before the tools are bound and so before the clock is first read. A repetition's
    first timed call is therefore not the first request of its client: the `PUT` was, and it
    opened the client's HTTP connection, which `httpx.Client` keeps for the next request
    unless the service closed it. That holds under all four fix values alike. The first timed
    call is the client's first `POST` and, under `client` and `both`, the first statement on
    the intent log's connection, which `open_intents` opens and sends nothing on.
    """
    dsn = env.get("EOA_PG_DSN")
    if not dsn:
        raise HarnessError(
            "EOA_PG_DSN must name the Postgres database of the ledgers and the checkpoints"
        )
    try:
        urls = {name: service_url(name, env) for name in SERVICES}
    except LookupError as error:
        raise HarnessError(f"the stack is not where a launcher puts it: {error}") from error

    def repeat(config: RunConfig, calls: int) -> tuple[list[float], Sequence[Effect]]:
        # psycopg needs libpq: imported only to run, so the unit tests load this module.
        from eoa.runtime.postgres import open_intents, open_saver

        with (
            ServiceClient(urls["payments"]) as payments,
            ServiceClient(urls["email"]) as email,
            open_saver(dsn) as saver,
            contextlib.ExitStack() as opened,
        ):
            clients = {"payments": payments, "email": email}
            for service, variants in config.service_variants().items():
                clients[service].set_variants(config.run_id, variants)
            logged = config.fix != "none" and worker.switches_of(config.fix).intent_log
            intents = opened.enter_context(open_intents(dsn)) if logged else None
            tools = worker.bind_tools(config, payments, email, intents)
            times = measure(config, calls, saver, tools)
        return times, read_ledger(dsn, config.run_id)

    return repeat


def _csv(columns: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)
    return out.getvalue()


def _write(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as error:
        raise HarnessError(f"{path} cannot be written: {error}") from error


def _ms(value: float) -> str:
    """A time in milliseconds, to the nanosecond the clock gives."""
    return f"{value:.6f}"


def run_bench(
    prefix: str,
    root: Path,
    recorded: Mapping[str, Any],
    repeat: Repeat,
    *,
    calls: int = CALLS,
    repetitions: int = REPETITIONS,
    out: TextIO | None = None,
) -> Path:
    """Run the benchmark under `prefix`; the directory it wrote (see the module docstring).

    `recorded` is the `versions.json` to write, whose `arch` is the architecture of every row.
    """
    out = out or sys.stdout
    for name, count in (("calls", calls), ("repetitions", repetitions)):
        if count < 1:
            raise HarnessError(f"{name} {count!r} must be at least 1")
    try:
        # The longest run id of this prefix: every one of them is then a run id.
        check_run_id(bench_config(prefix, "client", repetitions - 1).run_id)
    except ValueError as error:
        raise HarnessError(f"the prefix {prefix!r} names no run: {error}") from error
    directory = root / BENCH_ROOT / prefix
    try:
        directory.mkdir(parents=True)
    except FileExistsError as error:
        raise HarnessError(
            f"{directory} exists already: a prefix is used once, so a benchmark never writes"
            " over another's; take another prefix (--prefix, EOA_RUN_PREFIX)"
        ) from error
    except OSError as error:
        raise HarnessError(f"{directory} cannot be created: {error}") from error
    _write(directory / "versions.json", json.dumps(dict(recorded), indent=2) + "\n")
    arch = str(recorded["arch"])
    started = time.monotonic()
    summary: list[tuple[object, ...]] = []
    raw: list[tuple[object, ...]] = []
    # The blocks, interleaved by repetition; `order` is filled as they run, so it is what ran.
    timed: dict[tuple[str, int], list[float]] = {}
    order: dict[int, list[str]] = {}
    for repetition, fix in schedule(repetitions):
        config = bench_config(prefix, fix, repetition)
        try:
            times, effects = repeat(config, calls)
        except httpx.HTTPError as error:
            raise BenchError(f"run {config.run_id}: a call failed: {error!r}") from error
        if len(times) != calls:
            raise BenchError(f"run {config.run_id}: {len(times)} calls were timed, not {calls}")
        check_charges(config, calls, effects)
        timed[fix, repetition] = list(times)
        order.setdefault(repetition, []).append(fix)
    # The rows of both files are in the order of the fix values, whatever ran first.
    for fix in FIXES:
        pooled: list[float] = []
        for repetition in range(repetitions):
            times = timed[fix, repetition]
            pooled.extend(times)
            raw.extend((fix, arch, repetition, call, _ms(ms)) for call, ms in enumerate(times))
        p50, p99 = (percentile(pooled, percent) for percent in PERCENTILES)
        summary.append((fix, arch, len(pooled), _ms(p50), _ms(p99)))
        print(
            f"bench {fix} {arch}: {len(pooled)} calls, p50 {p50:.3f} ms, p99 {p99:.3f} ms"
            f" ({METHOD})",
            file=out,
            flush=True,
        )
    ran = [order[repetition] for repetition in sorted(order)]
    print(
        "bench order: " + "; ".join(f"r{r} {' '.join(fixes)}" for r, fixes in enumerate(ran)),
        file=out,
        flush=True,
    )
    method = {
        "percentile": METHOD,
        "percentile_definition": METHOD_DEFINITION,
        "percentiles": list(PERCENTILES),
        "unit": "ms",
        "clock": "time.perf_counter_ns",
        "timed": "one call of the tool worker.bind_tools gives, inside a node execution",
        "tool": TOOL,
        "fixes": list(FIXES),
        "calls": calls,
        "repetitions": repetitions,
        "order": ran,
        "order_definition": ORDER_DEFINITION,
        "durability": DURABILITY,
        "fault": "none",
    }
    _write(directory / "times.csv", _csv(TIMES_COLUMNS, raw))
    _write(directory / "method.json", json.dumps(method, indent=2) + "\n")
    # The summary last, and whole or not at all: its name appears by one rename.
    part = directory / "bench.csv.part"
    _write(part, _csv(CSV_COLUMNS, summary))
    try:
        os.replace(part, directory / "bench.csv")
    except OSError as error:
        raise HarnessError(f"{directory / 'bench.csv'} cannot be written: {error}") from error
    print(
        f"bench: {len(raw)} calls made in {time.monotonic() - started:.1f} s, each with its"
        f" charge in the ledger: {directory / 'bench.csv'}",
        file=out,
        flush=True,
    )
    return directory


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="python -m eoa.harness.bench",
        description="Time payments.charge calls under each fix value on the running stack.",
    )
    root.add_argument("--calls", type=int, default=CALLS, help="the calls of a repetition")
    root.add_argument(
        "--repetitions", type=int, default=REPETITIONS, help="the repetitions of a fix value"
    )
    root.add_argument("--prefix", help="the name of this execution (EOA_RUN_PREFIX; the UTC time)")
    root.add_argument("--root", type=Path, help="where experiments/bench/ goes (EOA_HARNESS_ROOT)")
    return root


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    repeat: Repeat | None = None,
) -> int:
    """Run the command; `env` and `repeat` stand in for the environment and the stack in tests."""
    args = parser().parse_args(argv)
    env = os.environ if env is None else env
    try:
        for name in ("calls", "repetitions"):
            if getattr(args, name) < 1:
                raise HarnessError(f"--{name} {getattr(args, name)!r} must be at least 1")
        recorded = versions(env, Path(env.get("EOA_IMAGE_VERSIONS") or IMAGE_VERSIONS))
        now = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        prefix = args.prefix or env.get("EOA_RUN_PREFIX") or now
        root = args.root or Path(env.get("EOA_HARNESS_ROOT") or HARNESS_ROOT)
        run_bench(
            prefix,
            root,
            recorded,
            repeat or live_repeat(env),
            calls=args.calls,
            repetitions=args.repetitions,
        )
    except BenchError as error:
        print(f"eoa.harness.bench: the measurement failed: {error}", file=sys.stderr)
        return EXIT_FAILED
    except HarnessError as error:
        print(f"eoa.harness.bench: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except Exception as error:
        # The last handler: a defect of the benchmark is never status 1 or 2.
        traceback.print_exc(file=sys.stderr)
        print(f"eoa.harness.bench: internal error: {error!r}", file=sys.stderr)
        return EXIT_INTERNAL
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
