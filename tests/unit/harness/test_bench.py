"""The benchmark of the fix's per-call overhead (ticket 4c.1, #16, AC1 to AC4).

`eoa.harness.bench` times `payments.charge` calls made through the tools the worker binds
(`worker.bind_tools`), inside a node of a compiled graph. Here the services are stand-ins that
keep what each call would put on the wire, the checkpointer is the in-memory one and the clock
is a list of readings, so each test states what is timed, under which key, and what is written.

- AC1: per fix value, `repetitions` times `calls` calls, one per node execution, each through
  the bound tool; one CSV row per fix value and architecture, and the raw times beside it.
- AC2: the percentile is the nearest rank, named in the sidecar; an empty list is an error.
- AC3: `versions.json` as a run's, a prefix used once, and no CSV after a call that failed.
- AC4: the ledger holds as many charges as calls, each under its own key.

`tests/integration/test_bench.py` shows the same on the real services and Postgres.
"""

from __future__ import annotations

import csv
import io
import json
import sys
import types
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from harness_fakes import GIT_SHA, IMAGE_ID
from langgraph.checkpoint.memory import InMemorySaver

from eoa.effects import MemoryIntentStore
from eoa.effects.key import logical_step_key
from eoa.harness import HarnessError, bench
from eoa.harness.run import versions
from eoa.runtime import worker
from eoa.services.contract import FIXES, TOOLS, RunConfig, Variants
from eoa.services.ledger import Effect, MemoryLedger

KEYED = ("client", "server", "both")


class Client:
    """A `ServiceClient` stand-in: it keeps each call's arguments and key, then records it."""

    def __init__(self, service: str, fail_at: int | None = None) -> None:
        self.ledger = MemoryLedger(TOOLS[service])
        self.sent: list[tuple[dict[str, Any], str | None]] = []
        self.variants: dict[str, Variants] = {}
        self.fail_at = fail_at

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def call(self, run_id: str, args: Mapping[str, Any], key: str | None = None) -> Effect:
        if self.fail_at == len(self.sent):
            request = httpx.Request("POST", "http://payments/effects")
            raise httpx.HTTPStatusError(
                "the stand-in fails this call",
                request=request,
                response=httpx.Response(500, request=request),
            )
        self.sent.append((dict(args), key))
        return self.ledger.record(run_id, args, key)

    def set_variants(self, run_id: str, variants: Variants) -> Variants:
        self.variants[run_id] = variants
        return variants


def readings(*durations_ns: int) -> Callable[[], int]:
    """A clock whose readings bracket calls of the given durations, with 1 s between calls."""
    ticks: list[int] = []
    now = 0
    for duration in durations_ns:
        now += 1_000_000_000
        ticks += [now, now + duration]
        now += duration
    return iter(ticks).__next__


def config_of(fix: str, repetition: int = 0) -> RunConfig:
    return bench.bench_config("p1", fix, repetition)


def measured(
    fix: str, calls: int, store: MemoryIntentStore | None = None, **clock: Any
) -> tuple[Client, Client, list[float]]:
    payments, email = Client("payments"), Client("email")
    tools = worker.bind_tools(config_of(fix), payments, email, store)
    times = bench.measure(config_of(fix), calls, InMemorySaver(), tools, **clock)
    return payments, email, times


# --- AC2: the percentile ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("durations", "percent", "expected"),
    [
        # The nearest rank: the value at rank ceil(percent / 100 * n) of the sorted list.
        ([15.0, 20.0, 35.0, 40.0, 50.0], 50, 35.0),
        ([15.0, 20.0, 35.0, 40.0, 50.0], 99, 50.0),
        ([50.0, 15.0, 40.0, 20.0, 35.0], 50, 35.0),
        ([1.0, 2.0, 3.0, 4.0], 50, 2.0),
        ([7.5], 50, 7.5),
        ([7.5], 99, 7.5),
        ([float(n) for n in range(1, 101)], 50, 50.0),
        ([float(n) for n in range(1, 101)], 99, 99.0),
        ([float(n) for n in range(1, 201)], 50, 100.0),
        ([float(n) for n in range(1, 201)], 99, 198.0),
        ([float(n) for n in range(1, 1001)], 99, 990.0),
        ([float(n) for n in range(1, 1001)], 100, 1000.0),
    ],
)
def test_ac2_the_percentile_is_the_nearest_rank(
    durations: list[float], percent: float, expected: float
) -> None:
    given = list(durations)
    assert bench.percentile(durations, percent) == expected
    assert durations == given, "the list given is not sorted in place"


def test_ac2_the_percentile_of_an_empty_list_is_an_error() -> None:
    with pytest.raises(ValueError, match="empty"):
        bench.percentile([], 50)


@pytest.mark.parametrize("percent", [0, -1, 100.5])
def test_ac2_a_percent_outside_its_range_is_an_error(percent: float) -> None:
    with pytest.raises(ValueError, match="percent"):
        bench.percentile([1.0, 2.0], percent)


def test_ac2_the_method_has_its_name() -> None:
    assert bench.METHOD == "nearest-rank"


# --- AC1: what is timed, and under which key --------------------------------------------------


@pytest.mark.parametrize("fix", FIXES)
def test_ac1_each_call_goes_through_the_tool_the_worker_binds(fix: str) -> None:
    store = MemoryIntentStore() if fix in ("client", "both") else None
    payments, email, times = measured(fix, 7, store)
    assert len(times) == 7
    assert [args for args, _key in payments.sent] == [{"amount_cents": bench.AMOUNT_CENTS}] * 7
    assert email.sent == [], "the benchmark calls payments.charge only"
    keys = [key for _args, key in payments.sent]
    if fix == "none":
        # The binding of v0.1.0: no decorator, no key.
        assert keys == [None] * 7
        return
    # One call per node execution: the n-th call is call 0 of the node `charge` at step n, so
    # its key differs from every other call's in the step.
    run_id = config_of(fix).run_id
    assert keys == [
        logical_step_key(run_id, step, "charge", ("__pregel_pull", "charge"), 0)
        for step in range(1, 8)
    ]
    assert len(set(keys)) == 7
    if store is not None:
        assert [(row.idempotency_key, row.state) for row in store.rows()] == [
            (key, "committed") for key in keys
        ]


def test_ac1_the_time_of_a_call_is_the_clock_around_the_bound_tool_alone() -> None:
    # 1.5 ms, 10 ms and 0.25 ms inside the tool; the second between two calls is not counted.
    _, _, times = measured("server", 3, clock=readings(1_500_000, 10_000_000, 250_000))
    assert times == [1.5, 10.0, 0.25]


def test_ac1_more_calls_than_langgraphs_default_recursion_limit_are_made() -> None:
    payments, _, times = measured("server", 40)
    assert (len(times), len(payments.sent)) == (40, 40)
    assert len({key for _args, key in payments.sent}) == 40


def test_ac1_a_call_that_fails_is_raised_and_not_retried() -> None:
    payments, email = Client("payments", fail_at=2), Client("email")
    tools = worker.bind_tools(config_of("server"), payments, email)
    with pytest.raises(httpx.HTTPStatusError):
        bench.measure(config_of("server"), 5, InMemorySaver(), tools)
    assert len(payments.sent) == 2


@pytest.mark.parametrize("calls", [0, -1])
def test_ac1_a_count_of_calls_under_one_is_refused(calls: int) -> None:
    with pytest.raises(ValueError, match="calls"):
        measured("none", calls)


def test_ac1_the_defaults_are_five_repetitions_of_200_calls_under_sync() -> None:
    assert (bench.CALLS, bench.REPETITIONS, bench.DURABILITY) == (200, 5, "sync")
    config = bench.bench_config("p1", "both", 4)
    assert config == RunConfig(
        run_id="p1-bench-both-r4", durability="sync", fault="none", fix="both", seed=4
    )
    # Every repetition of every fix value is a run of its own: its thread, its ledger rows.
    ids = {bench.bench_config("p1", fix, r).run_id for fix in FIXES for r in range(5)}
    assert len(ids) == 20


# --- AC4: the ledger holds the calls ----------------------------------------------------------


def charges(config: RunConfig, keys: Sequence[str | None]) -> list[Effect]:
    ledger = MemoryLedger(TOOLS["payments"])
    return [ledger.record(config.run_id, {"amount_cents": 1250}, key) for key in keys]


def test_ac4_n_charges_each_with_its_own_key_pass() -> None:
    bench.check_charges(config_of("none"), 3, charges(config_of("none"), [None, None, None]))
    for fix in KEYED:
        bench.check_charges(config_of(fix), 3, charges(config_of(fix), ["a", "b", "c"]))


@pytest.mark.parametrize(
    ("fix", "keys", "reason"),
    [
        ("none", [None, None], "2 charges"),
        ("none", [None, None, None, None], "4 charges"),
        ("server", ["a", "b"], "2 charges"),
        ("server", ["a", "b", "b"], "2 keys"),
        ("both", ["a", "b", None], "without a key"),
        ("none", [None, None, "c"], "fix none sends no key"),
    ],
)
def test_ac4_a_ledger_that_does_not_hold_the_calls_fails_the_benchmark(
    fix: str, keys: list[str | None], reason: str
) -> None:
    config = config_of(fix)
    with pytest.raises(bench.BenchError, match=reason):
        bench.check_charges(config, 3, charges(config, keys))


def test_ac4_a_row_of_another_tool_is_no_charge() -> None:
    config = config_of("none")
    email = MemoryLedger(TOOLS["email"])
    rows = [*charges(config, [None, None]), email.record(config.run_id, {"to": "x"}, None)]
    with pytest.raises(bench.BenchError, match=r"email\.send"):
        bench.check_charges(config, 3, rows)


# --- the live wiring: one repetition on the stack ---------------------------------------------


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stand-ins for the services and for Postgres, as `live_repeat` reaches them.

    psycopg needs libpq, which the unit tier lacks: the runtime's Postgres module is a stub
    that gives the in-memory checkpointer and intent log, and the ledger is read from the
    stand-in services.
    """
    opened: list[str] = []
    store = MemoryIntentStore()
    clients = {"http://payments": Client("payments"), "http://email": Client("email")}

    @contextmanager
    def open_saver(dsn: str) -> Iterator[InMemorySaver]:
        opened.append(f"saver {dsn}")
        yield InMemorySaver()

    @contextmanager
    def open_intents(dsn: str) -> Iterator[MemoryIntentStore]:
        opened.append(f"intents {dsn}")
        yield store

    def read_ledger(dsn: str, run_id: str) -> list[Effect]:
        opened.append(f"ledger {dsn}")
        return [row for client in clients.values() for row in client.ledger.effects(run_id)]

    postgres = types.ModuleType("eoa.runtime.postgres")
    postgres.open_saver = open_saver
    postgres.open_intents = open_intents
    monkeypatch.setitem(sys.modules, "eoa.runtime.postgres", postgres)
    monkeypatch.setattr(bench, "ServiceClient", lambda url: clients[url])
    monkeypatch.setattr(bench, "read_ledger", read_ledger)
    env = {
        "EOA_PG_DSN": "postgresql://stubbed",
        "EOA_PAYMENTS_URL": "http://payments",
        "EOA_EMAIL_URL": "http://email",
    }
    return {"opened": opened, "store": store, "clients": clients, "env": env}


@pytest.mark.parametrize("fix", FIXES)
def test_ac4_a_repetition_sets_the_variants_of_its_fix_and_leaves_n_charges(
    fix: str, live: dict[str, Any]
) -> None:
    config = config_of(fix, 2)
    times, effects = bench.live_repeat(live["env"])(config, 6)
    assert len(times) == 6
    # The services are told what a run of that fix value tells them, before any call.
    payments, email = live["clients"]["http://payments"], live["clients"]["http://email"]
    assert payments.variants == {config.run_id: config.service_variants()["payments"]}
    assert email.variants == {config.run_id: config.service_variants()["email"]}
    # The intent log is opened exactly when the fix value turns it on, as the worker does.
    logged = fix in ("client", "both")
    assert live["opened"] == ["saver postgresql://stubbed"] + (
        ["intents postgresql://stubbed"] if logged else []
    ) + ["ledger postgresql://stubbed"]
    assert len(live["store"].rows()) == (6 if logged else 0)
    # N calls, N charges, each under its own key.
    assert [effect.tool for effect in effects] == ["payments.charge"] * 6
    bench.check_charges(config, 6, effects)
    keys = {effect.idempotency_key for effect in effects}
    assert keys == {None} if fix == "none" else len(keys) == 6


def test_a_repetition_needs_the_dsn_and_the_services_addresses() -> None:
    with pytest.raises(HarnessError, match="EOA_PG_DSN"):
        bench.live_repeat({"EOA_PAYMENTS_URL": "http://p", "EOA_EMAIL_URL": "http://e"})
    with pytest.raises(HarnessError, match="EOA_PAYMENTS_URL"):
        bench.live_repeat({"EOA_PG_DSN": "postgresql://x", "EOA_EMAIL_URL": "http://e"})


# --- AC1 and AC3: what a benchmark writes -----------------------------------------------------


BASE_MS = {"none": 1.0, "client": 4.0, "server": 2.0, "both": 5.0}


class Repeats:
    """A `Repeat` that makes no call: repetition r of a fix takes `base + r + call / 1000` ms."""

    def __init__(
        self, fail: tuple[str, int] | None = None, short: tuple[str, int] | None = None
    ) -> None:
        self.fail = fail
        self.short = short
        self.made: list[tuple[RunConfig, int]] = []

    def __call__(self, config: RunConfig, calls: int) -> tuple[list[float], list[Effect]]:
        self.made.append((config, calls))
        if self.fail == (config.fix, config.seed):
            raise bench.BenchError(f"run {config.run_id}: call 3 failed")
        times = [BASE_MS[config.fix] + config.seed + call / 1000 for call in range(calls)]
        keys: list[str | None] = [
            None if config.fix == "none" else f"{config.run_id}-{call}" for call in range(calls)
        ]
        if self.short == (config.fix, config.seed):
            keys = keys[:-1]
        return times, charges(config, keys)


def recorded(env: dict[str, str], image_versions: Path) -> dict[str, Any]:
    return versions(env, image_versions)


def rows_of(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


ROTATED = (
    ["none", "client", "server", "both"],
    ["client", "server", "both", "none"],
    ["server", "both", "none", "client"],
    ["both", "none", "client", "server"],
    ["none", "client", "server", "both"],
)
"""The fix values of repetitions 0 to 4, in the order run: `FIXES` rotated left by the
repetition, so repetition 4 has the order of repetition 0."""


def blocks(repetitions: int) -> list[tuple[int, str]]:
    return [(repetition, fix) for repetition in range(repetitions) for fix in ROTATED[repetition]]


@pytest.mark.parametrize("repetitions", [1, 2, 5])
def test_the_schedule_interleaves_the_fix_values_by_repetition(repetitions: int) -> None:
    # A repetition is the four fix values, one block each, and the next repetition follows:
    # no fix value has all its repetitions at the end of the benchmark.
    assert bench.schedule(repetitions) == blocks(repetitions)


def test_the_schedule_of_one_repetition_and_of_two_are_stated() -> None:
    assert bench.schedule(1) == [(0, "none"), (0, "client"), (0, "server"), (0, "both")]
    assert bench.schedule(2)[4:] == [(1, "client"), (1, "server"), (1, "both"), (1, "none")]


@pytest.mark.parametrize("repetitions", [1, 2, 3, 5, 8])
def test_the_schedule_gives_each_fix_value_each_repetition_once(repetitions: int) -> None:
    made = bench.schedule(repetitions)
    assert len(made) == len(set(made)) == len(FIXES) * repetitions
    for fix in FIXES:
        assert [r for r, each in made if each == fix] == list(range(repetitions))


def test_the_positions_of_each_fix_value_in_five_repetitions_are_stated() -> None:
    # Position 1 is the first block of a repetition. Four rotations and five repetitions:
    # each fix value has every position once, and the position of repetition 0 twice.
    positions = {
        fix: [order.index(fix) + 1 for order in ROTATED[: bench.REPETITIONS]] for fix in FIXES
    }
    assert positions == {
        "none": [1, 4, 3, 2, 1],
        "client": [2, 1, 4, 3, 2],
        "server": [3, 2, 1, 4, 3],
        "both": [4, 3, 2, 1, 4],
    }
    assert bench.schedule(bench.REPETITIONS) == blocks(5)
    # With a multiple of four repetitions every fix value has every position equally often.
    eight = bench.schedule(8)
    for fix in FIXES:
        places = sorted(index % 4 for index, (_, each) in enumerate(eight) if each == fix)
        assert places == [0, 0, 1, 1, 2, 2, 3, 3]


@pytest.mark.parametrize("repetitions", [1, 2, 5])
def test_the_order_written_and_printed_is_the_order_run(
    repetitions: int, tmp_path: Path, env: dict[str, str], image_versions: Path
) -> None:
    repeat = Repeats()
    out = io.StringIO()
    directory = bench.run_bench(
        "p1",
        tmp_path,
        recorded(env, image_versions),
        repeat,
        calls=2,
        repetitions=repetitions,
        out=out,
    )
    ran = [(config.seed, config.fix) for config, _ in repeat.made]
    assert ran == blocks(repetitions)
    # The sidecar that names the percentile method names the order: per repetition, the fix
    # values in the order their blocks were run.
    method = json.loads((directory / "method.json").read_text(encoding="utf-8"))
    assert method["order"] == [list(ROTATED[r]) for r in range(repetitions)]
    assert [(r, fix) for r, fixes in enumerate(method["order"]) for fix in fixes] == ran
    assert "rotated" in method["order_definition"]
    (line,) = [each for each in out.getvalue().splitlines() if each.startswith("bench order: ")]
    assert line == "bench order: " + "; ".join(
        f"r{r} {' '.join(ROTATED[r])}" for r in range(repetitions)
    )
    # Each fix value keeps its count whatever its place.
    assert [row["count"] for row in rows_of(directory / "bench.csv")] == [str(2 * repetitions)] * 4


def test_the_order_written_is_what_ran_and_not_the_schedule_restated(
    tmp_path: Path,
    env: dict[str, str],
    image_versions: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Another schedule is run: the sidecar and the line name that one.
    other = [(0, "both"), (0, "none"), (0, "server"), (0, "client")]
    monkeypatch.setattr(bench, "schedule", lambda repetitions: other)
    repeat = Repeats()
    out = io.StringIO()
    directory = bench.run_bench(
        "p1", tmp_path, recorded(env, image_versions), repeat, calls=2, repetitions=1, out=out
    )
    assert [(config.seed, config.fix) for config, _ in repeat.made] == other
    method = json.loads((directory / "method.json").read_text(encoding="utf-8"))
    assert method["order"] == [["both", "none", "server", "client"]]
    assert "bench order: r0 both none server client\n" in out.getvalue()
    # The rows of both files stay in the order of the fix values, whatever was run first.
    assert [row["fix"] for row in rows_of(directory / "bench.csv")] == list(FIXES)


def test_ac1_the_csv_has_one_row_per_fix_value_with_count_p50_and_p99(
    tmp_path: Path, env: dict[str, str], image_versions: Path
) -> None:
    repeat = Repeats()
    out = io.StringIO()
    directory = bench.run_bench(
        "p1", tmp_path, recorded(env, image_versions), repeat, calls=10, repetitions=3, out=out
    )
    assert directory == tmp_path / "experiments" / "bench" / "p1"
    # 3 repetitions of the 4 fix values, each block of 10 calls, with no fault; a block's seed
    # is its repetition.
    assert [(config.seed, config.fix, calls) for config, calls in repeat.made] == [
        (repetition, fix, 10) for repetition, fix in blocks(3)
    ]
    assert {config.fault for config, _ in repeat.made} == {"none"}
    arch = recorded(env, image_versions)["arch"]
    rows = rows_of(directory / "bench.csv")
    assert list(rows[0]) == ["fix", "arch", "count", "p50_ms", "p99_ms"]
    assert [(row["fix"], row["arch"], row["count"]) for row in rows] == [
        (fix, arch, "30") for fix in FIXES
    ]
    # The 30 times of `none` are 1.000 to 1.009, 2.000 to 2.009 and 3.000 to 3.009: the 15th
    # of them sorted is 2.004 and the 30th 3.009, the nearest ranks of 50 and 99.
    assert (float(rows[0]["p50_ms"]), float(rows[0]["p99_ms"])) == (2.004, 3.009)
    assert (float(rows[3]["p50_ms"]), float(rows[3]["p99_ms"])) == (6.004, 7.009)
    # The file ends with its last row, and holds no other line.
    text = (directory / "bench.csv").read_text(encoding="utf-8")
    assert text.endswith("\n") and len(text.splitlines()) == 5
    assert "bench.csv" in out.getvalue() and "p99" in out.getvalue()


def test_ac1_the_raw_times_are_beside_the_csv_one_row_per_call(
    tmp_path: Path, env: dict[str, str], image_versions: Path
) -> None:
    directory = bench.run_bench(
        "p1", tmp_path, recorded(env, image_versions), Repeats(), calls=10, repetitions=3
    )
    arch = recorded(env, image_versions)["arch"]
    raw = rows_of(directory / "times.csv")
    assert list(raw[0]) == ["fix", "arch", "repetition", "call", "ms"]
    assert [(row["fix"], row["arch"], row["repetition"], row["call"]) for row in raw] == [
        (fix, arch, str(repetition), str(call))
        for fix in FIXES
        for repetition in range(3)
        for call in range(10)
    ]
    # The summary is the percentile of exactly these values.
    for row in rows_of(directory / "bench.csv"):
        times = [float(each["ms"]) for each in raw if each["fix"] == row["fix"]]
        assert len(times) == int(row["count"])
        assert float(row["p50_ms"]) == bench.percentile(times, 50)
        assert float(row["p99_ms"]) == bench.percentile(times, 99)
    assert sorted(path.name for path in directory.iterdir()) == sorted(bench.FILES)


def test_ac2_the_sidecar_names_the_percentile_method(
    tmp_path: Path, env: dict[str, str], image_versions: Path
) -> None:
    directory = bench.run_bench(
        "p1", tmp_path, recorded(env, image_versions), Repeats(), calls=10, repetitions=3
    )
    method = json.loads((directory / "method.json").read_text(encoding="utf-8"))
    assert method["percentile"] == "nearest-rank"
    assert (method["calls"], method["repetitions"], method["fixes"]) == (10, 3, list(FIXES))
    assert (method["tool"], method["durability"], method["unit"]) == (
        "payments.charge",
        "sync",
        "ms",
    )
    assert "ceil" in method["percentile_definition"]


def test_ac3_versions_json_holds_the_fields_a_runs_has(
    tmp_path: Path, env: dict[str, str], image_versions: Path
) -> None:
    given = recorded(env, image_versions)
    directory = bench.run_bench("p1", tmp_path, given, Repeats(), calls=2, repetitions=1)
    found = json.loads((directory / "versions.json").read_text(encoding="utf-8"))
    assert found == given
    assert (found["git_sha"], found["image_id"], found["launcher"]) == (
        GIT_SHA,
        IMAGE_ID,
        "allinone",
    )
    assert found["arch"] and found["host"] and found["python"]


def test_ac3_a_prefix_is_used_once(
    tmp_path: Path, env: dict[str, str], image_versions: Path
) -> None:
    given = recorded(env, image_versions)
    directory = bench.run_bench("p1", tmp_path, given, Repeats(), calls=2, repetitions=1)
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    again = Repeats()
    with pytest.raises(HarnessError, match="a prefix is used once"):
        bench.run_bench("p1", tmp_path, given, again, calls=3, repetitions=2)
    assert again.made == [], "no call is made under a prefix that was used"
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before


@pytest.mark.parametrize("fail", [("none", 0), ("both", 2)])
def test_ac3_a_call_that_fails_fails_the_benchmark_and_leaves_no_csv(
    fail: tuple[str, int], tmp_path: Path, env: dict[str, str], image_versions: Path
) -> None:
    with pytest.raises(bench.BenchError, match="call 3 failed"):
        bench.run_bench(
            "p1",
            tmp_path,
            recorded(env, image_versions),
            Repeats(fail=fail),
            calls=5,
            repetitions=3,
        )
    directory = tmp_path / "experiments" / "bench" / "p1"
    # Neither the summary nor the raw times: nothing there looks like a result.
    assert [path.name for path in directory.iterdir()] == ["versions.json"]


def test_ac4_a_repetition_whose_ledger_lacks_a_charge_fails_the_benchmark(
    tmp_path: Path, env: dict[str, str], image_versions: Path
) -> None:
    with pytest.raises(bench.BenchError, match="4 charges"):
        bench.run_bench(
            "p1",
            tmp_path,
            recorded(env, image_versions),
            Repeats(short=("server", 1)),
            calls=5,
            repetitions=3,
        )
    assert not (tmp_path / "experiments" / "bench" / "p1" / "bench.csv").exists()


def test_ac3_an_error_of_the_services_client_is_a_call_that_failed(
    tmp_path: Path, env: dict[str, str], image_versions: Path
) -> None:
    def repeat(config: RunConfig, calls: int) -> tuple[list[float], list[Effect]]:
        raise httpx.ConnectError("connection refused")

    with pytest.raises(bench.BenchError, match=r"p1-bench-none-r0.*ConnectError"):
        bench.run_bench("p1", tmp_path, recorded(env, image_versions), repeat)
    assert not (tmp_path / "experiments" / "bench" / "p1" / "bench.csv").exists()


def test_ac3_a_summary_that_cannot_be_written_leaves_none(
    tmp_path: Path, env: dict[str, str], image_versions: Path, disk_full: Callable[[str], None]
) -> None:
    disk_full("bench.csv.part")
    with pytest.raises(HarnessError, match=r"bench\.csv"):
        bench.run_bench(
            "p1", tmp_path, recorded(env, image_versions), Repeats(), calls=2, repetitions=1
        )
    assert not (tmp_path / "experiments" / "bench" / "p1" / "bench.csv").exists()


@pytest.mark.parametrize("prefix", ["a/b", "", "x" * 60])
def test_a_prefix_that_names_no_run_is_refused_before_anything_is_written(
    prefix: str, tmp_path: Path, env: dict[str, str], image_versions: Path
) -> None:
    repeat = Repeats()
    root = tmp_path / "root"
    with pytest.raises(HarnessError, match="prefix"):
        bench.run_bench(prefix, root, recorded(env, image_versions), repeat)
    assert repeat.made == [] and not root.exists()


# --- the command line -------------------------------------------------------------------------


def run_main(
    argv: list[str], env: dict[str, str], repeat: Repeats | None = None
) -> tuple[int, Repeats]:
    repeat = repeat or Repeats()
    return bench.main(argv, env=env, repeat=repeat), repeat


@pytest.fixture
def cli_env(env: dict[str, str], image_versions: Path, tmp_path: Path) -> dict[str, str]:
    return {
        **env,
        "EOA_IMAGE_VERSIONS": str(image_versions),
        "EOA_HARNESS_ROOT": str(tmp_path / "root"),
    }


def test_ac1_the_command_makes_five_repetitions_of_200_calls_for_each_fix_value(
    cli_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, repeat = run_main(["--prefix", "p1"], cli_env)
    assert status == 0, capsys.readouterr().err
    assert [(config.seed, config.fix, calls) for config, calls in repeat.made] == [
        (repetition, fix, 200) for repetition, fix in blocks(5)
    ]
    assert {fix: sum(1 for config, _ in repeat.made if config.fix == fix) for fix in FIXES} == {
        "none": 5,
        "client": 5,
        "server": 5,
        "both": 5,
    }
    directory = tmp_path / "root" / "experiments" / "bench" / "p1"
    assert [(row["fix"], row["count"]) for row in rows_of(directory / "bench.csv")] == [
        ("none", "1000"),
        ("client", "1000"),
        ("server", "1000"),
        ("both", "1000"),
    ]
    assert len(rows_of(directory / "times.csv")) == 4000
    assert str(directory / "bench.csv") in capsys.readouterr().out


def test_the_command_takes_a_small_count_a_root_and_the_prefix_of_the_environment(
    cli_env: dict[str, str], tmp_path: Path
) -> None:
    env = {**cli_env, "EOA_RUN_PREFIX": "fromenv"}
    argv = ["--calls", "3", "--repetitions", "2", "--root", str(tmp_path / "other")]
    status, repeat = run_main(argv, env)
    assert status == 0
    assert len(repeat.made) == 8 and {calls for _, calls in repeat.made} == {3}
    assert (tmp_path / "other" / "experiments" / "bench" / "fromenv" / "bench.csv").is_file()


def test_ac3_the_command_ends_with_1_after_a_failed_call_and_2_for_a_used_prefix(
    cli_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, _ = run_main(["--prefix", "p1", "--calls", "5"], cli_env, Repeats(fail=("client", 1)))
    assert status == 1
    assert "call 3 failed" in capsys.readouterr().err
    directory = tmp_path / "root" / "experiments" / "bench" / "p1"
    assert not (directory / "bench.csv").exists()
    # The prefix was used, by a benchmark that failed: it is not used again.
    status, repeat = run_main(["--prefix", "p1"], cli_env)
    assert status == 2 and repeat.made == []
    assert "a prefix is used once" in capsys.readouterr().err


@pytest.mark.parametrize("missing", ["EOA_GIT_SHA", "EOA_IMAGE_ID", "EOA_LAUNCHER"])
def test_ac3_without_the_commit_the_image_id_or_the_launcher_nothing_runs(
    missing: str, cli_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {name: value for name, value in cli_env.items() if name != missing}
    status, repeat = run_main(["--prefix", "p1"], env)
    assert status == 2 and repeat.made == []
    assert missing in capsys.readouterr().err
    assert not (tmp_path / "root").exists()


@pytest.mark.parametrize("argv", [["--calls", "0"], ["--repetitions", "0"]])
def test_a_count_under_one_is_refused_by_the_command(
    argv: list[str], cli_env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    status, repeat = run_main([*argv, "--prefix", "p1"], cli_env)
    assert status == 2 and repeat.made == []
    assert "at least 1" in capsys.readouterr().err


def test_an_error_the_benchmark_does_not_expect_ends_the_command_with_70(
    cli_env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    def repeat(config: RunConfig, calls: int) -> tuple[list[float], list[Effect]]:
        raise RuntimeError("a defect")

    assert bench.main(["--prefix", "p1"], env=cli_env, repeat=repeat) == 70
    assert "internal error" in capsys.readouterr().err


def test_without_a_stack_the_command_ends_with_2(
    cli_env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    # No `repeat` given: the command reaches for the stack, and the environment names none.
    assert bench.main(["--prefix", "p1"], env=cli_env) == 2
    assert "EOA_PG_DSN" in capsys.readouterr().err
