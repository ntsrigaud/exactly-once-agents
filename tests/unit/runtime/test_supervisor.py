"""Unit tests of the supervisor and its `events.jsonl` (ticket 2.3, AC2 and AC4).

The worker is the fake of `conftest.py`, a real child process: the supervisor starts it, sees
it die by SIGKILL, reaps it and restarts it, as it does the real worker.
"""

from __future__ import annotations

import io
import json
import sys
import threading
import time
import types
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from eoa.runtime import launch, supervisor
from eoa.services.contract import EVENT_FIELDS, EVENTS, RunConfig

Env = Callable[[str], dict[str, str]]


def config(durability: str = "async", fault: str = "T4") -> RunConfig:
    return RunConfig(run_id=f"sup-{durability}-{fault}", durability=durability, fault=fault)


def supervise(
    tmp_path: Path, run: RunConfig, fake_worker: Any, env: dict[str, str], **kwargs: Any
) -> tuple[supervisor.Outcome, list[dict[str, Any]]]:
    """`supervisor.supervise` with the fake worker; the thread holds a checkpoint unless told.

    The fake worker runs no graph and saves nothing, so what the thread holds at a restart is
    the test's to say (`holds_checkpoint`), as Postgres says it to the agent host's supervisor.
    """
    path = tmp_path / "events.jsonl"
    events = supervisor.Events(path, run.run_id)
    kwargs.setdefault("holds_checkpoint", lambda run_id: True)
    outcome = supervisor.supervise(
        run, events, tmp_path / "workers", env, argv=fake_worker, **kwargs
    )
    return outcome, supervisor.read_events(path)


def names(events: list[dict[str, Any]]) -> list[str]:
    return [event["event"] for event in events]


def test_a_worker_that_completes_is_one_start_and_no_restart(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    outcome, events = supervise(tmp_path, config(), fake_worker, plan_env("ok"))
    assert outcome.to_json() == {"run_id": "sup-async-T4", "status": "run_complete", "restarts": 0}
    assert names(events) == ["run_start", "worker_start", "run_complete"]


@pytest.mark.parametrize("durability", ["exit", "async", "sync"])
@pytest.mark.parametrize(("held", "resume"), [(True, "invoke_none"), (False, "resubmit")])
def test_a_killed_worker_is_restarted_and_its_events_say_how_it_enters_the_thread(
    tmp_path: Path, fake_worker: Any, plan_env: Env, durability: str, held: bool, resume: str
) -> None:
    """Ticket 4.3, AC13: `resume` is the worker's re-submission rule, not the durability.

    With `invoke(None, config)` when the thread holds a checkpoint, by re-submitting the input
    when it holds none (ADR 0007, Section 3). The supervisor asks what the thread holds once
    per restart, after the dead worker is reaped, and both events of the restart say it.
    """
    asked: list[tuple[str, list[str]]] = []
    path = tmp_path / "events.jsonl"

    def holds_checkpoint(run_id: str) -> bool:
        asked.append((run_id, names(supervisor.read_events(path))))
        return held

    run = config(durability)
    outcome, events = supervise(
        tmp_path, run, fake_worker, plan_env("kill,ok"), holds_checkpoint=holds_checkpoint
    )
    assert (outcome.status, outcome.restarts) == ("run_complete", 1)
    assert names(events) == [
        "run_start",
        "worker_start",
        "crash",
        "restart",
        "worker_start",
        "run_complete",
    ]
    crash = events[2]
    assert crash["signal"] == "SIGKILL"
    assert (crash["point"], crash["node"], crash["occurrence"]) == ("T4", "charge", 1)
    assert (events[3]["attempt"], events[3]["resume"]) == (1, resume)
    starts = [event for event in events if event["event"] == "worker_start"]
    assert [(event["attempt"], event["resume"]) for event in starts] == [(0, "start"), (1, resume)]
    # Asked once, for this run, once the crash of attempt 0 was recorded and before the restart.
    assert asked == [(run.run_id, ["run_start", "worker_start", "crash"])]


def test_each_restart_asks_what_the_thread_holds_then(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    """Ticket 4.3, AC13: an empty thread, then one that holds a checkpoint, in one run."""
    answers = iter([False, True])
    outcome, events = supervise(
        tmp_path,
        config(),
        fake_worker,
        plan_env("kill,fail,ok"),
        holds_checkpoint=lambda run_id: next(answers),
    )
    assert (outcome.status, outcome.restarts) == ("run_complete", 2)
    assert [
        (event["event"], event["attempt"], event["resume"])
        for event in events
        if event["event"] in ("worker_start", "restart")
    ] == [
        ("worker_start", 0, "start"),
        ("restart", 1, "resubmit"),
        ("worker_start", 1, "resubmit"),
        ("restart", 2, "invoke_none"),
        ("worker_start", 2, "invoke_none"),
    ]


def test_a_run_without_a_restart_never_asks_what_the_thread_holds(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    def holds_checkpoint(run_id: str) -> bool:
        raise AssertionError("attempt 0 submits the input: nothing is asked")

    outcome, events = supervise(
        tmp_path, config(), fake_worker, plan_env("ok"), holds_checkpoint=holds_checkpoint
    )
    assert (outcome.status, events[1]["resume"]) == ("run_complete", "start")


def test_the_default_probe_asks_the_checkpointer_of_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket 4.3, AC13: without a probe, the supervisor asks Postgres as the worker will.

    psycopg needs libpq, which the unit tier lacks, so the runtime's Postgres module is a
    stub here; `tests/integration/test_crashpoints.py` asks the real one.
    """
    asked: list[tuple[str, str, dict[str, Any]]] = []
    postgres = types.ModuleType("eoa.runtime.postgres")
    postgres.thread_holds_checkpoint = lambda dsn, run_id, **bounds: (
        asked.append((dsn, run_id, bounds)) or run_id == "held"
    )
    monkeypatch.setitem(sys.modules, "eoa.runtime.postgres", postgres)
    probe = supervisor.checkpoint_probe({"EOA_PG_DSN": "postgresql://stubbed"})
    assert asked == [], "the probe asked before any restart"
    assert (probe("held"), probe("empty")) == (True, False)
    # The probe's connection is bounded: both bounds are passed by name, from the constants.
    bounds = {
        "connect_timeout_s": supervisor.PROBE_CONNECT_TIMEOUT_S,
        "statement_timeout_s": supervisor.PROBE_STATEMENT_TIMEOUT_S,
    }
    assert asked == [
        ("postgresql://stubbed", "held", bounds),
        ("postgresql://stubbed", "empty", bounds),
    ]
    with pytest.raises(RuntimeError, match="EOA_PG_DSN"):
        supervisor.checkpoint_probe({})("held")


def test_the_bounds_of_the_probe_are_named_and_below_the_bound_of_a_worker() -> None:
    """A Postgres that hangs holds a run's slot for a probe no longer than for a worker.

    The probe runs between two workers, where `WORKER_TIMEOUT_S` covers nothing. libpq takes
    `connect_timeout` in whole seconds, and no less than 2.
    """
    assert isinstance(supervisor.PROBE_CONNECT_TIMEOUT_S, int)
    assert supervisor.PROBE_CONNECT_TIMEOUT_S == 5
    assert supervisor.PROBE_STATEMENT_TIMEOUT_S == 10.0
    one_probe = supervisor.PROBE_CONNECT_TIMEOUT_S + supervisor.PROBE_STATEMENT_TIMEOUT_S
    assert one_probe < supervisor.WORKER_TIMEOUT_S


def resumes(events: list[dict[str, Any]]) -> list[tuple[str, int, str | None]]:
    """The `resume` of each `worker_start` and `restart` event, with its attempt."""
    return [
        (event["event"], event["attempt"], event["resume"])
        for event in events
        if event["event"] in ("worker_start", "restart")
    ]


def test_a_probe_that_fails_once_leaves_the_restart_to_the_worker_and_the_run_goes_on(
    tmp_path: Path, fake_worker: Any, plan_env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    """A probe's error (Postgres away at a restart) neither ends the run nor leaves `supervise`.

    The events of that restart carry `resume` `null`: the supervisor does not know what the
    thread holds, and the worker decides by its own read. The next restart asks again.
    """
    answers: list[Any] = [ConnectionError("postgres is away"), True]

    def holds_checkpoint(run_id: str) -> bool:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return bool(answer)

    workers = supervisor.Workers()
    run = config()
    outcome, events = supervise(
        tmp_path,
        run,
        fake_worker,
        plan_env("kill,kill,ok"),
        holds_checkpoint=holds_checkpoint,
        workers=workers,
    )
    assert outcome.to_json() == {"run_id": run.run_id, "status": "run_complete", "restarts": 2}
    assert names(events) == [
        "run_start",
        "worker_start",
        "crash",
        "restart",
        "worker_start",
        "crash",
        "restart",
        "worker_start",
        "run_complete",
    ]
    assert resumes(events) == [
        ("worker_start", 0, "start"),
        ("restart", 1, None),
        ("worker_start", 1, None),
        ("restart", 2, "invoke_none"),
        ("worker_start", 2, "invoke_none"),
    ]
    assert answers == [], "a restart did not ask what the thread holds"
    # Every worker is reaped (`no_child_remains` too) and none is left in the live set.
    assert workers._live == set() and workers._starting == set()
    err = capsys.readouterr().err
    assert err.endswith("\n") and len(err.splitlines()) == 1, err
    assert err.startswith(f"supervisor: run {run.run_id}: ") and "attempt 1" in err, err
    assert "ConnectionError('postgres is away')" in err, err


def test_a_probe_that_always_fails_ends_the_run_at_the_restart_limit_as_before(
    tmp_path: Path, fake_worker: Any, plan_env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    """With Postgres away for good the workers fail too: `run_failed`, reason `restart limit`.

    As in v0.1.0, where the supervisor asked nothing: the run has its end event, the reply
    has its status, and nothing is raised to the agent host.
    """

    def holds_checkpoint(run_id: str) -> bool:
        raise OSError("no route to postgres")

    workers = supervisor.Workers()
    run = config()
    outcome, events = supervise(
        tmp_path,
        run,
        fake_worker,
        plan_env("kill"),
        holds_checkpoint=holds_checkpoint,
        workers=workers,
    )
    assert outcome.to_json() == {"run_id": run.run_id, "status": "run_failed", "restarts": 3}
    assert names(events).count("worker_start") == 4 and names(events).count("crash") == 4
    assert resumes(events) == [
        ("worker_start", 0, "start"),
        *[(name, attempt, None) for attempt in (1, 2, 3) for name in ("restart", "worker_start")],
    ]
    assert (events[-1]["event"], events[-1]["reason"]) == ("run_failed", "restart limit")
    assert workers._live == set() and workers._starting == set()
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 3, lines
    assert all("OSError('no route to postgres')" in line for line in lines), lines
    assert ["attempt 1" in lines[0], "attempt 2" in lines[1], "attempt 3" in lines[2]] == [True] * 3


def test_a_probe_error_whose_line_cannot_be_written_still_does_not_leave_supervise(
    tmp_path: Path, fake_worker: Any, plan_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The line goes through `supervisor.report`: a closed standard error loses it only."""

    def holds_checkpoint(run_id: str) -> bool:
        raise OSError("no route to postgres")

    refused = RefusesWrites(ValueError("I/O operation on closed file"))
    monkeypatch.setattr(sys, "stderr", refused)
    outcome, events = supervise(
        tmp_path, config(), fake_worker, plan_env("kill,ok"), holds_checkpoint=holds_checkpoint
    )
    assert refused.asked == 1, "the supervisor did not try to write the probe's error"
    assert (outcome.status, outcome.restarts) == ("run_complete", 1)
    assert resumes(events)[1:] == [("restart", 1, None), ("worker_start", 1, None)]


def stand_in_psycopg(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """A loaded `psycopg` with its `Error` and `OperationalError`: the unit tier has no libpq."""
    psycopg = types.ModuleType("psycopg")
    psycopg.Error = type("Error", (Exception,), {})
    psycopg.OperationalError = type("OperationalError", (psycopg.Error,), {})
    monkeypatch.setitem(sys.modules, "psycopg", psycopg)
    return psycopg


def raising(error: BaseException) -> supervisor.HoldsCheckpoint:
    def holds_checkpoint(run_id: str) -> bool:
        raise error

    return holds_checkpoint


@pytest.mark.parametrize(
    "kind", ["OSError", "ConnectionRefusedError", "TimeoutError", "psycopg.OperationalError"]
)
def test_ac1_a_failure_to_reach_or_read_the_checkpointer_is_caught_and_answered_null(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    """Ticket #153, AC1: the errors `restart_resume` catches, and what it makes of each.

    The socket's own errors (`OSError`) and every error psycopg raises (`psycopg.Error`: a
    connect that fails or passes its bound, a statement the server ended, a connection lost).
    """
    psycopg = stand_in_psycopg(monkeypatch)
    errors: dict[str, Exception] = {
        "OSError": OSError("no route to postgres"),
        "ConnectionRefusedError": ConnectionRefusedError("refused"),
        "TimeoutError": TimeoutError("timed out"),
        "psycopg.OperationalError": psycopg.OperationalError("connection timeout expired"),
    }
    error = errors[kind]
    assert supervisor.restart_resume("r-1", 2, raising(error)) is None
    err = capsys.readouterr().err
    assert err.endswith("\n") and len(err.splitlines()) == 1, err
    assert err.startswith("supervisor: run r-1: ") and "attempt 2" in err, err
    assert repr(error) in err, err


def test_ac1_the_errors_caught_name_psycopg_only_once_it_is_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket #153, AC1: the supervisor never imports psycopg to know its errors.

    An error of psycopg can only be raised once psycopg is loaded, so its class is read from
    the loaded modules; without it, on a host without libpq, the socket's errors are left.
    """
    psycopg = stand_in_psycopg(monkeypatch)
    assert supervisor.checkpointer_errors() == (OSError, psycopg.Error)
    # As where the import of psycopg failed or was never asked: no entry, or an empty one.
    monkeypatch.delitem(sys.modules, "psycopg")
    assert supervisor.checkpointer_errors() == (OSError,)
    monkeypatch.setitem(sys.modules, "psycopg", None)
    assert supervisor.checkpointer_errors() == (OSError,)
    # An `Error` of a module that is not the loaded psycopg is not one of them.
    with pytest.raises(psycopg.Error):
        supervisor.restart_resume("r-1", 1, raising(psycopg.Error("of another module")))


@pytest.mark.parametrize(
    "error",
    [
        TypeError("thread_holds_checkpoint() got an unexpected keyword argument"),
        AttributeError("'NoneType' object has no attribute 'get_tuple'"),
        KeyError("thread_id"),
        ValueError("not a checkpoint"),
        RuntimeError("a bug of the probe"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_ac1_an_error_of_the_probe_s_own_code_is_not_turned_into_resume_null(
    capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    """Ticket #153, AC1: a programming error is raised unchanged, and nothing is reported."""
    with pytest.raises(type(error)) as raised:
        supervisor.restart_resume("r-1", 1, raising(error))
    assert raised.value is error
    assert capsys.readouterr().err == ""


def test_ac1_a_probe_without_its_dsn_is_a_wiring_error_and_is_not_caught() -> None:
    """Ticket #153, AC1: the agent host refuses to start without `EOA_PG_DSN`, so a probe that
    has none was built wrongly: its `RuntimeError` is not a Postgres that is away."""
    with pytest.raises(RuntimeError, match="EOA_PG_DSN"):
        supervisor.restart_resume("r-1", 1, supervisor.checkpoint_probe({}))


def test_ac1_a_programming_error_of_the_probe_leaves_supervise_with_nothing_running(
    tmp_path: Path, fake_worker: Any, plan_env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ticket #153, AC1: how the run of an uncaught probe error ends.

    The error leaves `supervise` unchanged, after the dead worker was reaped and before any
    other starts: the run's events stop at the `crash`, with no `restart` and no end event,
    no worker is alive or in a start, and the fixture `no_child_remains` finds no child.
    """
    error = TypeError("a bug of the probe")
    workers = supervisor.Workers()
    run = config()
    path = tmp_path / "events.jsonl"
    with pytest.raises(TypeError) as raised:
        supervisor.supervise(
            run,
            supervisor.Events(path, run.run_id),
            tmp_path / "workers",
            plan_env("kill,ok"),
            argv=fake_worker,
            workers=workers,
            holds_checkpoint=raising(error),
        )
    assert raised.value is error
    assert names(supervisor.read_events(path)) == ["run_start", "worker_start", "crash"]
    assert workers._live == set() and workers._starting == set()
    assert not workers.stopped
    # Only attempt 0 ran: no worker was started after the error.
    assert sorted(log.name for log in (tmp_path / "workers").iterdir()) == [f"{run.run_id}-0.log"]
    assert capsys.readouterr().err == ""


def test_the_supervisor_restarts_at_most_three_times(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    outcome, events = supervise(tmp_path, config(), fake_worker, plan_env("kill"))
    assert (outcome.status, outcome.restarts) == ("run_failed", 3)
    assert supervisor.MAX_RESTARTS == 3
    assert names(events).count("worker_start") == 4
    assert names(events).count("crash") == 4
    assert names(events).count("restart") == 3
    assert names(events)[-1] == "run_failed"


def test_a_worker_that_exits_with_an_error_is_restarted_too(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    outcome, events = supervise(tmp_path, config(), fake_worker, plan_env("fail,ok"))
    assert (outcome.status, outcome.restarts) == ("run_complete", 1)
    crash = events[2]
    assert (crash["event"], crash["exit"], crash["signal"]) == ("crash", 3, None)
    assert crash["point"] is None


def test_a_worker_past_its_bound_is_killed_reaped_and_fails_the_run(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    started = time.monotonic()
    outcome, events = supervise(tmp_path, config(), fake_worker, plan_env("hang"), timeout_s=1.0)
    assert time.monotonic() - started < 10
    assert (outcome.status, outcome.restarts) == ("run_failed", 0)
    assert names(events) == ["run_start", "worker_start", "run_failed"]
    assert events[-1]["reason"] == "timeout"


def test_every_event_has_a_utc_timestamp_the_run_id_and_a_known_name(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    """AC4: every crash and restart is recorded with a timestamp."""
    before = datetime.now(UTC)
    _, events = supervise(tmp_path, config(), fake_worker, plan_env("kill,kill,ok"))
    after = datetime.now(UTC)
    assert names(events).count("crash") == 2 and names(events).count("restart") == 2
    for event in events:
        assert set(EVENT_FIELDS) <= set(event), event
        assert event["run_id"] == "sup-async-T4"
        assert event["event"] in EVENTS
        ts = datetime.fromisoformat(event["ts"])
        assert ts.utcoffset() == timedelta(0)
        assert before - timedelta(seconds=1) <= ts <= after + timedelta(seconds=1)
    stamps = [datetime.fromisoformat(event["ts"]) for event in events]
    assert stamps == sorted(stamps)


def test_events_are_appended_one_json_object_per_line(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    events = supervisor.Events(path, "r-1")
    events.emit("run_start")
    supervisor.Events(path, "r-1").emit("worker_start", attempt=0)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["event"] for line in lines] == ["run_start", "worker_start"]
    with pytest.raises(ValueError, match="nap"):
        events.emit("nap")


def test_each_worker_writes_its_output_to_its_own_log(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    run = config()
    supervise(tmp_path, run, fake_worker, plan_env("kill,ok"))
    first = (tmp_path / "workers" / f"{run.run_id}-0.log").read_text(encoding="utf-8")
    second = (tmp_path / "workers" / f"{run.run_id}-1.log").read_text(encoding="utf-8")
    assert '"crashpoint": "T4"' in first
    assert '"done": true' in second


def test_the_real_worker_command_runs_the_worker_module() -> None:
    run = config()
    argv = supervisor.worker_argv(run, 2)
    assert argv[1:3] == ["-m", "eoa.runtime.worker"]
    assert RunConfig.from_json(json.loads(argv[3])) == run
    assert argv[4] == "2"


# The bound on a wait of the tests below for another thread: reached only by a failing test.
WAIT_S = 5.0


class StandInWorker:
    """What `Workers` and `supervise` use of a `subprocess.Popen`, without a process.

    It stands for a process that runs until it is killed: `wait` returns only once `kill` was
    called, as the wait for a real process returns only once the process has ended. A
    `supervise` therefore cannot reap this worker, and take it out of the live set, before a
    `stop` has read that set and killed it (ticket #137, the race of the first stop test below).

    A `wait` that no `kill` ends returns after `WAIT_S`, whatever its `timeout`, and is not
    counted: the worker is then not `dead`, so the test fails and does not hang.
    """

    pid = 4242

    def __init__(self) -> None:
        self._killed = threading.Event()
        self.waited = False

    @property
    def killed(self) -> bool:
        return self._killed.is_set()

    def kill(self) -> None:
        self._killed.set()

    def wait(self, timeout: float | None = None) -> int:
        if self._killed.wait(WAIT_S):
            self.waited = True
        return -9

    @property
    def dead(self) -> bool:
        return self.killed and self.waited


def in_thread(call: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    """`call` in a daemon thread, and the list its result lands in; a hung one fails its test."""
    results: list[Any] = []
    thread = threading.Thread(target=lambda: results.append(call()), daemon=True)
    thread.start()
    return thread, results


def test_two_starts_at_once_do_not_wait_for_each_others_popen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket #72, AC2: both starts are inside `Popen` at once, and a `stop` then kills both."""
    both_inside = threading.Barrier(2)

    def popen(*args: Any, **kwargs: Any) -> StandInWorker:
        # Passed only once the other start is in its `Popen` too: a start that waits for this
        # one to return never gets here, and the barrier breaks.
        both_inside.wait(timeout=WAIT_S)
        return StandInWorker()

    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = supervisor.Workers()
    starts = [in_thread(lambda: workers.start(["worker"], io.BytesIO(), {})) for _ in range(2)]
    for thread, _ in starts:
        thread.join(2 * WAIT_S + 1)
    started = [worker for _, results in starts for worker in results]
    assert len(started) == 2, "a start waited for the other's Popen"
    workers.stop()
    assert all(worker.dead for worker in started)


def test_a_stop_during_a_start_kills_the_worker_whose_popen_was_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ticket #72, AC2: a start past the `stopped` check ends `Popen` only after the `stop` began.

    The `stop` returns only once that worker is started, killed and reaped: none is left alive.
    """
    inside = threading.Event()
    release = threading.Event()
    made: list[StandInWorker] = []

    def popen(*args: Any, **kwargs: Any) -> StandInWorker:
        inside.set()
        assert release.wait(WAIT_S)
        made.append(StandInWorker())
        return made[-1]

    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = supervisor.Workers()
    told = TellsItsWaits(workers._lock)
    monkeypatch.setattr(workers, "_none_starting", told)
    run = config()
    events_path = tmp_path / "events.jsonl"
    running, outcomes = in_thread(
        lambda: supervisor.supervise(
            run,
            supervisor.Events(events_path, run.run_id),
            tmp_path / "workers",
            {},
            argv=lambda _run, _attempt: ["worker"],
            workers=workers,
        )
    )
    assert inside.wait(WAIT_S)

    def stop() -> list[bool]:
        workers.stop()
        # What the stop left behind it, read at its return.
        return [worker.dead for worker in made]

    stopping, left = in_thread(stop)
    # No wait on a clock: the stop tells the test that it waits for the start, however late
    # its thread reaches it, and `Popen` is released only then. A stop that does not wait for
    # the start never tells, with no worker to kill.
    assert told.waits.acquire(timeout=WAIT_S), "the stop does not wait for the start"
    assert stopping.is_alive(), "the stop returned while a Popen was in flight"
    release.set()
    stopping.join(WAIT_S)
    running.join(WAIT_S)
    assert left == [[True]]
    assert [outcome.status for outcome in outcomes] == ["run_failed"]
    events = supervisor.read_events(events_path)
    assert names(events) == ["run_start", "worker_start", "run_failed"]
    assert events[-1]["reason"] == "stopped"
    # After the stop no start reaches `Popen`.
    assert workers.start(["worker"], io.BytesIO(), {}) is None
    assert len(made) == 1


def test_a_start_whose_popen_fails_does_not_hold_back_a_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def popen(*args: Any, **kwargs: Any) -> StandInWorker:
        raise OSError("no such worker")

    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = supervisor.Workers()
    with pytest.raises(OSError, match="no such worker"):
        workers.start(["worker"], io.BytesIO(), {})
    stopping, _ = in_thread(workers.stop)
    stopping.join(WAIT_S)
    assert not stopping.is_alive()


class Interrupted(BaseException):
    """What the stand-in locks raise where an asynchronous exception could land.

    Not an `Exception`, as a `KeyboardInterrupt` is not; and not a `KeyboardInterrupt`, which
    pytest takes for a request to end the session when it leaves a test.
    """


class InterruptedOnce:
    """The lock of `Workers`, with an `Interrupted` right after its first release.

    An asynchronous exception can land between any two instructions: this puts one where a
    start has just been counted and has not yet reached `Popen`.
    """

    def __init__(self, lock: threading.Lock) -> None:
        self._lock = lock
        self.interrupted = False

    def __enter__(self) -> bool:
        return self._lock.acquire()

    def __exit__(self, *exc: object) -> None:
        self._lock.release()
        if not self.interrupted:
            self.interrupted = True
            raise Interrupted


def test_the_interrupt_of_the_stand_in_lock_cannot_end_the_pytest_session() -> None:
    """Ticket #132, AC5: an escape from `pytest.raises` fails one test, not the session.

    pytest takes a `KeyboardInterrupt` or a `SystemExit` that leaves a test for a request to
    end the session; an `Exception` could be caught by a later `except Exception` in `start`.
    """
    lock = InterruptedOnce(threading.Lock())
    caught: BaseException | None = None
    try:
        with lock:
            pass
    except BaseException as error:
        caught = error
    assert caught is not None
    assert not isinstance(caught, KeyboardInterrupt | SystemExit | Exception)


def test_a_start_interrupted_once_counted_does_not_hold_back_a_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A start that ends between its count and its `Popen` is no longer counted as starting."""
    reached: list[Any] = []
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *a, **k: reached.append(a))
    workers = supervisor.Workers()
    # The condition `stop` waits on keeps the real lock, which this stand-in takes and releases.
    monkeypatch.setattr(workers, "_lock", InterruptedOnce(workers._lock))
    with pytest.raises(Interrupted):
        workers.start(["worker"], io.BytesIO(), {})
    assert reached == []
    stopping, _ = in_thread(workers.stop)
    stopping.join(WAIT_S)
    assert not stopping.is_alive(), "the stop waits for a start that has ended"
    assert workers.start(["worker"], io.BytesIO(), {}) is None


# Ticket #132: the wait of `stop` for the starts in flight has a bound.

# The bound of a `stop` that a test makes give its wait up; the test waits it out for real.
GIVE_UP_S = 0.05
# The bound of a `stop` whose wait the test ends itself: above every other wait of that test.
NEVER_S = 8 * WAIT_S


def bounded(stop_wait_s: float) -> supervisor.Workers:
    """A `Workers` whose `stop` waits at most `stop_wait_s` for the starts in flight.

    The bound is set on the object, where the constructor argument lands: against a `Workers`
    without a bound these tests then fail on the wait itself, not on an unknown argument.
    """
    workers = supervisor.Workers()
    workers.stop_wait_s = stop_wait_s
    return workers


class InterruptedBeforeItsFinallyHold:
    """The lock of `Workers`, with an `Interrupted` in place of the second hold of each start.

    A start takes the lock for its `stopped` check, then in its `finally`. While `armed`, every
    second hold is refused before the lock is taken: the window the review of PR #130 left
    open, in which the start's token stays in `_starting` and its worker enters no set.
    """

    def __init__(self, lock: threading.Lock) -> None:
        self._lock = lock
        self.armed = True
        self._holds = 0

    def __enter__(self) -> bool:
        if self.armed:
            self._holds += 1
            if self._holds % 2 == 0:
                raise Interrupted
        return self._lock.acquire()

    def __exit__(self, *exc: object) -> None:
        self._lock.release()


class TellsItsWaits(threading.Condition):
    """The condition of `Workers`; `waits` goes up each time a `stop` begins a wait on it.

    The lock is held then and released only inside the wait, so a test that has taken `waits`
    and then takes the lock finds that `stop` waiting.
    """

    def __init__(self, lock: threading.Lock) -> None:
        super().__init__(lock)
        self.waits = threading.Semaphore(0)

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.release()
        return super().wait(timeout)


class HeldPopen:
    """A `Popen` that tells the test it was entered, then returns or raises when released."""

    def __init__(
        self,
        error: BaseException | None = None,
        make: Callable[[], StandInWorker] = StandInWorker,
    ) -> None:
        self.inside = threading.Event()
        self.release = threading.Event()
        self.made: list[StandInWorker] = []
        self._error = error
        self._make = make

    def __call__(self, *args: Any, **kwargs: Any) -> StandInWorker:
        self.inside.set()
        assert self.release.wait(NEVER_S)
        if self._error is not None:
            raise self._error
        self.made.append(self._make())
        return self.made[-1]


def test_a_stop_ends_within_its_bound_when_a_start_never_leaves_starting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket #132, AC1: a token that stays in `_starting` does not hold a `stop` for ever."""
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *a, **k: StandInWorker())
    workers = bounded(GIVE_UP_S)
    lock = InterruptedBeforeItsFinallyHold(workers._lock)
    monkeypatch.setattr(workers, "_lock", lock)
    with pytest.raises(Interrupted):
        workers.start(["worker"], io.BytesIO(), {})
    lock.armed = False
    assert len(workers._starting) == 1
    stopping, _ = in_thread(workers.stop)
    stopping.join(WAIT_S)
    assert not stopping.is_alive(), "the stop waits without a bound for a start that never ends"
    assert workers.start(["worker"], io.BytesIO(), {}) is None
    # The bound is named in the code, and a `Workers` has it unless it is given another.
    assert supervisor.Workers().stop_wait_s == supervisor.STOP_WAIT_S
    assert supervisor.Workers(stop_wait_s=GIVE_UP_S).stop_wait_s == GIVE_UP_S


def test_the_bound_of_a_stop_leaves_time_to_kill_and_reap_before_the_launcher_kills() -> None:
    """Ticket #132, AC1: the bound's reason, held against the launcher's own bound.

    The launcher sends the agent host SIGTERM, then SIGKILL `launch.STOP_TIMEOUT_S` later; a
    `stop` that waited that long would be killed before it killed its workers.
    """
    assert 0 < 2 * supervisor.STOP_WAIT_S <= launch.STOP_TIMEOUT_S


def test_a_stop_that_gave_up_says_how_many_starts_had_not_ended_and_kills_the_live_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ticket #132, AC2: one line on standard error, and the live workers killed and reaped."""
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *a, **k: StandInWorker())
    workers = bounded(GIVE_UP_S)
    live = [workers.start(["worker"], io.BytesIO(), {}) for _ in range(2)]
    lock = InterruptedBeforeItsFinallyHold(workers._lock)
    monkeypatch.setattr(workers, "_lock", lock)
    for _ in range(3):
        with pytest.raises(Interrupted):
            workers.start(["worker"], io.BytesIO(), {})
    lock.armed = False
    stopping, _ = in_thread(workers.stop)
    stopping.join(WAIT_S)
    assert not stopping.is_alive(), "the stop waits without a bound for a start that never ends"
    err = capsys.readouterr().err
    assert err.endswith("\n") and len(err.splitlines()) == 1, err
    assert err.startswith("workers: stop gave up its wait") and "starts not ended: 3" in err, err
    assert [worker is not None and worker.dead for worker in live] == [True, True]
    # A later stop returns at once: it does not wait for the same starts or report them again.
    again, _ = in_thread(workers.stop)
    again.join(WAIT_S)
    assert not again.is_alive()
    assert capsys.readouterr().err == ""


def test_a_start_that_ends_after_a_stop_gave_up_kills_and_reaps_its_own_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket #132, AC3: the late start returns its worker, dead and in no set."""
    popen = HeldPopen()
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = bounded(GIVE_UP_S)
    starting, started = in_thread(lambda: workers.start(["worker"], io.BytesIO(), {}))
    assert popen.inside.wait(WAIT_S)
    stopping, _ = in_thread(workers.stop)
    stopping.join(WAIT_S)
    try:
        assert not stopping.is_alive(), "the stop waits for a Popen that has not returned"
        assert popen.made == []
    finally:
        popen.release.set()
    starting.join(WAIT_S)
    assert len(popen.made) == 1 and started == popen.made
    assert popen.made[0].dead, "the worker of a start that ended after the stop is left alive"
    assert workers._live == set() and workers._starting == set()
    # The supervisor's own report of the reaped worker finds nothing to take out.
    workers.reaped(popen.made[0])
    assert workers._live == set()


def test_a_run_whose_start_ends_after_a_stop_gave_up_fails_as_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ticket #132, AC3: the run records the worker that was made, then that it was stopped."""
    popen = HeldPopen()
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = bounded(GIVE_UP_S)
    run = config()
    events_path = tmp_path / "events.jsonl"
    running, outcomes = in_thread(
        lambda: supervisor.supervise(
            run,
            supervisor.Events(events_path, run.run_id),
            tmp_path / "workers",
            {},
            argv=lambda _run, _attempt: ["worker"],
            workers=workers,
        )
    )
    assert popen.inside.wait(WAIT_S)
    stopping, _ = in_thread(workers.stop)
    stopping.join(WAIT_S)
    try:
        assert not stopping.is_alive(), "the stop waits for a Popen that has not returned"
    finally:
        popen.release.set()
    running.join(WAIT_S)
    assert [worker.dead for worker in popen.made] == [True]
    assert [outcome.status for outcome in outcomes] == ["run_failed"]
    events = supervisor.read_events(events_path)
    assert names(events) == ["run_start", "worker_start", "run_failed"]
    assert (events[1]["pid"], events[-1]["reason"]) == (StandInWorker.pid, "stopped")


def test_a_late_start_whose_popen_fails_raises_its_error_and_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket #132, AC3: a late start without a worker has none to kill, and still ends."""
    popen = HeldPopen(OSError("no such worker"))
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = bounded(GIVE_UP_S)

    def start() -> str:
        with pytest.raises(OSError, match="no such worker"):
            workers.start(["worker"], io.BytesIO(), {})
        return "raised"

    starting, raised = in_thread(start)
    assert popen.inside.wait(WAIT_S)
    stopping, _ = in_thread(workers.stop)
    stopping.join(WAIT_S)
    try:
        assert not stopping.is_alive(), "the stop waits for a Popen that has not returned"
    finally:
        popen.release.set()
    starting.join(WAIT_S)
    assert raised == ["raised"]
    assert workers._live == set() and workers._starting == set()


def test_two_stops_at_once_both_return_and_report_the_given_up_wait_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ticket #132, AC2: whichever stop gives up first reports; the other only returns."""
    popen = HeldPopen()
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = bounded(GIVE_UP_S)
    starting, started = in_thread(lambda: workers.start(["worker"], io.BytesIO(), {}))
    assert popen.inside.wait(WAIT_S)
    stops = [in_thread(workers.stop) for _ in range(2)]
    for stopping, _ in stops:
        stopping.join(WAIT_S)
    try:
        assert not any(stopping.is_alive() for stopping, _ in stops)
        err = capsys.readouterr().err
        assert len(err.splitlines()) == 1 and "starts not ended: 1" in err, err
    finally:
        popen.release.set()
    starting.join(WAIT_S)
    assert [worker.dead for worker in started] == [True]


def test_a_wake_up_with_a_start_in_flight_does_not_end_the_wait_of_a_stop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ticket #132, AC4: within the bound a `stop` waits for the start, as before, and is silent.

    A refused start notifies the condition while the `Popen` of another is in flight: the
    `stop` wakes, finds the start still counted, and waits again.
    """
    popen = HeldPopen()
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = bounded(NEVER_S)
    told = TellsItsWaits(workers._lock)
    monkeypatch.setattr(workers, "_none_starting", told)
    starting, started = in_thread(lambda: workers.start(["worker"], io.BytesIO(), {}))
    assert popen.inside.wait(WAIT_S)
    stopping, _ = in_thread(workers.stop)
    assert told.waits.acquire(timeout=WAIT_S), "the stop does not wait for the start"
    assert workers.start(["worker"], io.BytesIO(), {}) is None
    assert told.waits.acquire(timeout=WAIT_S), "the stop woke and did not wait again"
    assert stopping.is_alive()
    popen.release.set()
    stopping.join(WAIT_S)
    starting.join(WAIT_S)
    assert not stopping.is_alive()
    assert [worker.dead for worker in started] == [True]
    assert workers._live == set(started)
    assert capsys.readouterr().err == ""


# Ticket #137: after a `stop` that gave up, the agent host waits for the late starts to end.


class HeldReap(StandInWorker):
    """A worker whose reap the test holds: `wait` tells the test it was entered, then waits."""

    def __init__(self) -> None:
        super().__init__()
        self.reaping = threading.Event()
        self.release = threading.Event()

    def wait(self, timeout: float | None = None) -> int:
        self.reaping.set()
        assert self.release.wait(NEVER_S)
        return super().wait(timeout)


def test_a_late_start_is_counted_until_it_has_killed_and_reaped_its_worker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ticket #137, AC1: a start has ended only once its own kill and reap are over.

    A wait of 0 s reads the count and returns: the test reads it while the start is inside
    `Popen`, then while it is inside the reap of its worker, then after it.
    """
    worker = HeldReap()
    popen = HeldPopen(make=lambda: worker)
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = bounded(GIVE_UP_S)
    starting, started = in_thread(lambda: workers.start(["worker"], io.BytesIO(), {}))
    assert popen.inside.wait(WAIT_S)
    try:
        workers.stop()
        assert "starts not ended: 1" in capsys.readouterr().err
        assert workers.wait_for_late_starts(0) == 1
    finally:
        popen.release.set()
    try:
        assert worker.reaping.wait(WAIT_S), "the late start does not reap its worker"
        assert worker.killed
        assert workers.wait_for_late_starts(0) == 1, "a start not yet reaped counts as ended"
    finally:
        worker.release.set()
    starting.join(WAIT_S)
    assert not starting.is_alive()
    assert started == [worker] and worker.dead
    assert workers.wait_for_late_starts(0) == 0
    assert workers._live == set() and workers._starting == set()
    # The wait writes nothing: the line of its bound is its caller's.
    assert capsys.readouterr().err == ""


def test_the_wait_for_the_late_starts_ends_when_the_last_one_has_reaped_its_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket #137, AC1: the wait returns 0 once the start is over, well before its bound."""
    popen = HeldPopen()
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = bounded(GIVE_UP_S)
    told = TellsItsWaits(workers._lock)
    monkeypatch.setattr(workers, "_none_starting", told)
    starting, _ = in_thread(lambda: workers.start(["worker"], io.BytesIO(), {}))
    assert popen.inside.wait(WAIT_S)
    workers.stop()
    assert told.waits.acquire(timeout=WAIT_S)

    def wait() -> tuple[int, list[bool]]:
        left = workers.wait_for_late_starts(NEVER_S)
        # What the wait left behind it, read at its return.
        return left, [worker.dead for worker in popen.made]

    waiting, found = in_thread(wait)
    try:
        assert told.waits.acquire(timeout=WAIT_S), "nothing waits for the late start"
        assert waiting.is_alive() and popen.made == []
    finally:
        popen.release.set()
    waiting.join(WAIT_S)
    starting.join(WAIT_S)
    assert found == [(0, [True])]


def test_the_wait_for_the_late_starts_gives_up_at_its_bound_and_says_how_many_are_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket #137, AC2: a `Popen` that does not return is counted, and the wait still ends."""
    popen = HeldPopen()
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    workers = bounded(GIVE_UP_S)
    starts = [in_thread(lambda: workers.start(["worker"], io.BytesIO(), {}))[0] for _ in range(2)]
    assert popen.inside.wait(WAIT_S)
    try:
        workers.stop()
        waiting, left = in_thread(lambda: workers.wait_for_late_starts(GIVE_UP_S))
        waiting.join(WAIT_S)
        assert not waiting.is_alive(), "the wait for the late starts has no bound"
        # One start at least is inside `Popen`; the other is there or about to be refused.
        assert left in ([1], [2])
    finally:
        popen.release.set()
    for start in starts:
        start.join(WAIT_S)
    assert workers.wait_for_late_starts(0) == 0


def test_the_wait_for_the_late_starts_takes_no_time_when_none_is_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket #137, AC4: after a stop that did not give up, nothing is waited for."""
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *a, **k: StandInWorker())
    workers = bounded(NEVER_S)
    live = workers.start(["worker"], io.BytesIO(), {})
    workers.stop()
    waiting, left = in_thread(lambda: workers.wait_for_late_starts(NEVER_S))
    waiting.join(WAIT_S)
    assert not waiting.is_alive(), "the wait is held with no start in flight"
    assert left == [0]
    assert live is not None and live.dead


class RefusesWrites:
    """A standard error that cannot be written to: `write` raises `error`."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.asked = 0

    def write(self, text: str) -> int:
        self.asked += 1
        raise self.error

    def flush(self) -> None:
        """Nothing was written."""


def given_up_with_two_live(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[supervisor.Workers, list[Any]]:
    """A `Workers` with two live workers and one start that never ends: its `stop` gives up."""
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *a, **k: StandInWorker())
    workers = bounded(GIVE_UP_S)
    live = [workers.start(["worker"], io.BytesIO(), {}) for _ in range(2)]
    lock = InterruptedBeforeItsFinallyHold(workers._lock)
    monkeypatch.setattr(workers, "_lock", lock)
    with pytest.raises(Interrupted):
        workers.start(["worker"], io.BytesIO(), {})
    lock.armed = False
    return workers, live


@pytest.mark.parametrize(
    "error",
    [OSError(9, "Bad file descriptor"), ValueError("I/O operation on closed file")],
    ids=["OSError", "ValueError"],
)
def test_a_stop_that_cannot_write_its_line_kills_and_reaps_the_live_set_and_returns(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Ticket #137, AC3: a closed standard error does not make `stop` end by an exception."""
    workers, live = given_up_with_two_live(monkeypatch)
    refused = RefusesWrites(error)
    monkeypatch.setattr(sys, "stderr", refused)
    workers.stop()
    assert refused.asked == 1, "the stop did not try to write its line"
    assert [worker.dead for worker in live] == [True, True]
    # The start that never ended is still what the agent host's second wait finds.
    assert workers.wait_for_late_starts(0) == 1


def test_a_stop_whose_line_fails_for_another_reason_still_kills_the_live_set_and_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket #137, AC3: only the errors of a write that cannot be made are let go."""
    workers, live = given_up_with_two_live(monkeypatch)
    monkeypatch.setattr(sys, "stderr", RefusesWrites(TypeError("not a text stream")))
    with pytest.raises(TypeError, match="not a text stream"):
        workers.stop()
    assert [worker.dead for worker in live] == [True, True]
