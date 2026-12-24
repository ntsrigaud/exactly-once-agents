"""Unit tests of the supervisor and its `events.jsonl` (ticket 2.3, AC2 and AC4).

The worker is the fake of `conftest.py`, a real child process: the supervisor starts it, sees
it die by SIGKILL, reaps it and restarts it, as it does the real worker.
"""

from __future__ import annotations

import io
import json
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from eoa.runtime import supervisor
from eoa.runtime.worker import resume_input, resume_mode
from eoa.services.contract import EVENT_FIELDS, EVENTS, RunConfig

Env = Callable[[str], dict[str, str]]


def config(durability: str = "async", fault: str = "T4") -> RunConfig:
    return RunConfig(run_id=f"sup-{durability}-{fault}", durability=durability, fault=fault)


def supervise(
    tmp_path: Path, run: RunConfig, fake_worker: Any, env: dict[str, str], **kwargs: Any
) -> tuple[supervisor.Outcome, list[dict[str, Any]]]:
    path = tmp_path / "events.jsonl"
    events = supervisor.Events(path, run.run_id)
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


@pytest.mark.parametrize(
    ("durability", "resume"),
    [("exit", "resubmit"), ("async", "invoke_none"), ("sync", "invoke_none")],
)
def test_a_killed_worker_is_restarted_and_resumes_the_thread(
    tmp_path: Path, fake_worker: Any, plan_env: Env, durability: str, resume: str
) -> None:
    """AC2: under `async` and `sync` with `invoke(None, config)`; under `exit` by re-submitting."""
    outcome, events = supervise(tmp_path, config(durability), fake_worker, plan_env("kill,ok"))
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
    assert [event["attempt"] for event in events if event["event"] == "worker_start"] == [0, 1]


@pytest.mark.parametrize(
    ("durability", "resumed"), [("exit", True), ("async", False), ("sync", False)]
)
def test_the_restarted_worker_passes_none_or_the_original_input(
    durability: str, resumed: bool
) -> None:
    run = config(durability)
    assert resume_mode(run, 0) == "start"
    assert resume_input(run, 0) == {
        "run_id": run.run_id,
        "amount_cents": 1250,
        "email": "customer@example.test",
    }
    assert (resume_input(run, 1) == resume_input(run, 0)) is resumed
    assert (resume_input(run, 2) is None) is not resumed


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
    """What `Workers` and `supervise` use of a `subprocess.Popen`, without a process."""

    pid = 4242

    def __init__(self) -> None:
        self.killed = False
        self.waited = False

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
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
    # The one wait on a clock: nothing tells the test that a stop is waiting. A stop that does
    # not wait for the start returns here, with no worker to kill.
    stopping.join(0.3)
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
