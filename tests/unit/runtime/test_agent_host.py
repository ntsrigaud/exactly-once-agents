"""Unit tests of the agent host, its client and its launcher (ticket 2.3, AC3 to AC5).

The agent host serves on a free port of 127.0.0.1 in a thread of the test; its workers are the
fake of `conftest.py`, real child processes. The services' health is injected.

The SIGTERM test (ticket 3.4, AC1) is the exception: a signal handler needs a main thread, so
`agent_host.serve` runs there in a child process, with a worker that hangs.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import signal
import subprocess
import sys
import threading
import time
import types
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import IO, Any

import httpx
import pytest

from eoa.runtime import agent_host, launch, supervisor
from eoa.runtime.client import AgentHostClient, agent_host_url
from eoa.services.contract import RunConfig

Env = Callable[[str], dict[str, str]]


class Host:
    def __init__(self, server: Any, state: Path) -> None:
        self.server = server
        self.state = state
        self.url = f"http://127.0.0.1:{server.server_address[1]}"

    def client(self) -> AgentHostClient:
        return AgentHostClient(self.url)


def serve(
    tmp_path: Path,
    fake_worker: Any,
    env: dict[str, str],
    healthy: Callable[[], dict[str, str]] | None = None,
    *,
    holds_checkpoint: supervisor.HoldsCheckpoint = lambda run_id: True,
    max_runs: int = agent_host.MAX_RUNS,
) -> Iterator[Host]:
    state = tmp_path / "agent-host"
    host = agent_host.AgentHost(
        state,
        env,
        argv=fake_worker,
        services=healthy or (lambda: {"payments": "ok", "email": "ok"}),
        max_runs=max_runs,
        # The fake worker saves nothing: what its thread holds at a restart is said here.
        holds_checkpoint=holds_checkpoint,
    )
    server = agent_host.make_server("127.0.0.1", 0, host)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Host(server, state)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


@pytest.fixture
def host(tmp_path: Path, fake_worker: Any, plan_env: Env) -> Iterator[Host]:
    yield from serve(tmp_path, fake_worker, plan_env("kill,ok"))


def run_config(run_id: str, durability: str = "async") -> RunConfig:
    return RunConfig(run_id=run_id, durability=durability, fault="T4")


def test_health_is_ok_when_both_services_answer(host: Host) -> None:
    with host.client() as client:
        assert client.health() == {
            "service": "agent-host",
            "status": "ok",
            "services": {"payments": "ok", "email": "ok"},
        }


def test_health_fails_while_a_service_does_not_answer(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    def down() -> dict[str, str]:
        return {"payments": "ok", "email": "unreachable"}

    for host in serve(tmp_path, fake_worker, plan_env("ok"), down):
        reply = httpx.get(host.url + "/health", timeout=5)
        assert reply.status_code == 503
        assert reply.json()["services"]["email"] == "unreachable"


def test_a_run_replies_with_the_frozen_fields_after_its_workers_are_reaped(host: Host) -> None:
    with host.client() as client:
        reply = client.run(run_config("h-1"))
        assert reply == {"run_id": "h-1", "status": "run_complete", "restarts": 1}
        events = [json.loads(line) for line in client.events("h-1").splitlines()]
    assert [event["event"] for event in events] == [
        "run_start",
        "worker_start",
        "crash",
        "restart",
        "worker_start",
        "run_complete",
    ]
    # The agent host keeps the run's events in its own run directory (ADR 0005, Section 5).
    path = host.state / "experiments" / "runs" / "h-1" / "events.jsonl"
    assert [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] == events


def test_a_run_whose_probe_fails_is_answered_with_its_status_and_gives_its_slot_back(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    """A probe's error at a restart does not close the connection without a reply.

    ADR 0005: the reply's `status` is `run_complete` or `run_failed`. A harness that gets no
    reply stops its whole shard. With one slot, the second run is served only once the first
    gave the slot back.
    """

    def holds_checkpoint(run_id: str) -> bool:
        raise ConnectionError("postgres is away")

    hosts = serve(
        tmp_path, fake_worker, plan_env("kill"), holds_checkpoint=holds_checkpoint, max_runs=1
    )
    for host in hosts:
        with host.client() as client:
            for run_id in ("h-probe-1", "h-probe-2"):
                reply = client.run(run_config(run_id))
                assert reply == {"run_id": run_id, "status": "run_failed", "restarts": 3}
                events = [json.loads(line) for line in client.events(run_id).splitlines()]
                end = events[-1]
                assert (end["event"], end["reason"]) == ("run_failed", "restart limit")
                restarts = [event for event in events if event["event"] == "restart"]
                assert [event["resume"] for event in restarts] == [None, None, None]
            assert client.health()["status"] == "ok"


def test_ac1_a_programming_error_of_the_probe_ends_its_request_and_the_host_serves_on(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    """Ticket #153, AC1: a probe error that is no failure to reach Postgres is not hidden.

    It is not turned into `resume` `null`: it leaves the supervisor, the request's connection
    closes without a reply, and the run has no end event, so the harness stops on it instead
    of measuring a run whose supervisor is broken. Nothing is left behind: the dead worker
    was reaped (`no_child_remains`), the run's slot is given back (with one slot, the next
    run is served), and the agent host answers its health check and the next runs.
    """

    def holds_checkpoint(run_id: str) -> bool:
        if run_id == "h-bug":
            raise TypeError("a bug of the probe")
        return True

    hosts = serve(
        tmp_path, fake_worker, plan_env("kill,ok"), holds_checkpoint=holds_checkpoint, max_runs=1
    )
    for host in hosts:
        with host.client() as client:
            with pytest.raises(httpx.RemoteProtocolError):
                client.run(run_config("h-bug"))
            events = [json.loads(line) for line in client.events("h-bug").splitlines()]
            assert [event["event"] for event in events] == ["run_start", "worker_start", "crash"]
            assert client.health()["status"] == "ok"
            # The slot is free again, and a probe that answers is still asked and obeyed.
            reply = client.run(run_config("h-next"))
            assert reply == {"run_id": "h-next", "status": "run_complete", "restarts": 1}
            # The run that ended by the error was run: it is not run a second time.
            with pytest.raises(httpx.HTTPStatusError) as refused:
                client.run(run_config("h-bug"))
            assert refused.value.response.status_code == 409


def test_a_run_id_already_run_is_refused(host: Host) -> None:
    with host.client() as client:
        client.run(run_config("h-2"))
        with pytest.raises(httpx.HTTPStatusError) as caught:
            client.run(run_config("h-2"))
    assert caught.value.response.status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"run_id": "h-3", "durability": "eventually", "fault": "T4"},
        {"run_id": "../x", "durability": "sync", "fault": "none"},
        {"run_id": "h-3", "durability": "sync"},
        {"run_id": "h-3", "durability": "sync", "fault": "T4", "colour": "red"},
    ],
)
def test_an_invalid_run_request_is_refused_and_runs_nothing(
    host: Host, body: dict[str, Any]
) -> None:
    reply = httpx.post(host.url + "/runs", json=body, timeout=10)
    assert reply.status_code == 422, reply.text
    assert not (host.state / "experiments" / "runs").exists() or not any(
        (host.state / "experiments" / "runs").iterdir()
    )


def test_the_events_of_an_unknown_run_are_not_found(host: Host) -> None:
    reply = httpx.get(host.url + "/runs/nope/events", timeout=5)
    assert reply.status_code == 404


def test_concurrent_runs_run_side_by_side(tmp_path: Path, fake_worker: Any, plan_env: Env) -> None:
    """AC3: the agent host runs concurrent runs at once, each reaped before its reply."""
    runs = [run_config(f"c-{index}") for index in range(3)]
    for host in serve(tmp_path, fake_worker, plan_env("sleep:1.5")):
        started = time.monotonic()
        with host.client() as client, ThreadPoolExecutor(len(runs)) as pool:
            replies = list(pool.map(client.run, runs))
            events = {
                run.run_id: [json.loads(line) for line in client.events(run.run_id).splitlines()]
                for run in runs
            }
        elapsed = time.monotonic() - started
    assert [reply["status"] for reply in replies] == ["run_complete"] * len(runs)
    assert elapsed < 1.5 * len(runs), elapsed

    def ts(run_id: str, name: str) -> datetime:
        return next(
            datetime.fromisoformat(event["ts"])
            for event in events[run_id]
            if event["event"] == name
        )

    # Every worker started before any run completed: they ran side by side.
    assert max(ts(run.run_id, "worker_start") for run in runs) < min(
        ts(run.run_id, "run_complete") for run in runs
    )


def test_a_stop_kills_and_reaps_the_workers_of_the_runs_in_flight(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    """AC4 under a stop (SIGTERM): no worker outlives the agent host, and none restarts."""
    agent = agent_host.AgentHost(
        tmp_path / "agent-host",
        plan_env("hang"),
        argv=fake_worker,
        services=lambda: {"payments": "ok", "email": "ok"},
    )
    runs = [run_config(f"s-{index}") for index in range(2)]

    def started(run_id: str) -> bool:
        path = agent.events_path(run_id)
        return path.is_file() and '"worker_start"' in path.read_text(encoding="utf-8")

    with ThreadPoolExecutor(len(runs)) as pool:
        replies = [
            pool.submit(agent.run, json.dumps(run.to_json()).encode("utf-8")) for run in runs
        ]
        deadline = time.monotonic() + 10
        while not all(started(run.run_id) for run in runs) and time.monotonic() < deadline:
            time.sleep(0.05)
        stopped = time.monotonic()
        agent.stop()
        bodies = [json.loads(reply.result(timeout=10)[2]) for reply in replies]
    assert time.monotonic() - stopped < 5
    assert [body["status"] for body in bodies] == ["run_failed"] * len(runs)
    for run in runs:
        events = [
            json.loads(line)
            for line in agent.events_path(run.run_id).read_text(encoding="utf-8").splitlines()
        ]
        assert [event["event"] for event in events] == ["run_start", "worker_start", "run_failed"]
        assert events[-1]["reason"] == "stopped"
    # A run that comes after the stop starts no worker.
    late = run_config("s-late")
    assert (
        json.loads(agent.run(json.dumps(late.to_json()).encode("utf-8"))[2])["status"]
        == "run_failed"
    )


# `agent_host.serve` in a child process, with a worker that hangs. psycopg needs libpq, which the
# unit tier lacks, so the checkpointer's `setup` is a stub. Once `serve` is over, the child says
# whether it still has a child of its own, running or not yet reaped.
SERVING_HOST = """
import json, os, sys, types
postgres = types.ModuleType("eoa.runtime.postgres")
postgres.setup = lambda dsn: None
postgres.ensure_intent_table = lambda dsn: None
sys.modules["eoa.runtime.postgres"] = postgres
from eoa.runtime import agent_host
def hang(config, attempt):
    return [sys.executable, "-c", "import time; time.sleep(60)"]
try:
    agent_host.serve(os.environ, argv=hang)
finally:
    try:
        os.waitpid(-1, os.WNOHANG)
        left = True
    except ChildProcessError:
        left = False
    print(json.dumps({"children_left": left}), flush=True)
"""


def process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# The longest a test waits for a line of its child: a child that never writes fails the test
# then, not at the job's limit (#99). A start of the agent host takes a second or two.
LINE_WAIT_S = 30.0


def line_within(stream: IO[str], seconds: float) -> str:
    """The next line of a child's `stream`; a TimeoutError when it has not come in `seconds`.

    Read from the pipe itself, one byte at a time and only when one is there, so no read blocks
    and nothing past the line is taken: `stream` must not have been read before. An empty or
    unfinished line means the child closed its output.
    """
    deadline = time.monotonic() + seconds
    line = b""
    while not line.endswith(b"\n"):
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([stream], [], [], left)[0]:
            raise TimeoutError(f"no line from the child within {seconds} s; read {line!r}")
        byte = os.read(stream.fileno(), 1)
        if not byte:
            break
        line += byte
    return line.decode("utf-8")


def silent_child(code: str) -> subprocess.Popen[str]:
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)


def stop_child(child: subprocess.Popen[str]) -> None:
    if child.poll() is None:
        child.kill()
    child.wait()
    assert child.stdout is not None
    child.stdout.close()


@pytest.mark.parametrize(
    ("code", "read"),
    [
        # The child writes nothing, as an agent host that hangs before it serves.
        ("import time; time.sleep(3)", "b''"),
        # A line that never ends is no line: the wait is for the newline.
        ("import sys, time; sys.stdout.write('{'); sys.stdout.flush(); time.sleep(3)", "b'{'"),
    ],
)
def test_the_wait_for_a_child_s_line_fails_within_its_bound(code: str, read: str) -> None:
    """#99, AC1: a child that writes no line fails the wait at the bound, not when it exits."""
    child = silent_child(code)
    try:
        assert child.stdout is not None
        started = time.monotonic()
        with pytest.raises(TimeoutError) as caught:
            line_within(child.stdout, 0.5)
        assert time.monotonic() - started < 2.5
        assert str(caught.value) == f"no line from the child within 0.5 s; read {read}"
    finally:
        stop_child(child)


def test_the_wait_for_a_child_s_line_returns_the_line_and_leaves_the_rest() -> None:
    child = silent_child("print('first'); print('second')")
    try:
        assert child.stdout is not None
        assert line_within(child.stdout, LINE_WAIT_S) == "first\n"
        assert child.stdout.read() == "second\n"
    finally:
        stop_child(child)


def test_the_wait_for_a_child_s_line_ends_at_once_when_the_child_closes_its_output() -> None:
    child = silent_child("pass")
    try:
        assert child.stdout is not None
        assert line_within(child.stdout, LINE_WAIT_S) == ""
    finally:
        stop_child(child)


def test_sigterm_to_a_serving_agent_host_kills_and_reaps_its_worker_then_exits_0(
    tmp_path: Path,
) -> None:
    """Ticket 3.4, AC1 (#71): the SIGTERM handler of `serve` and the stop in its `finally`."""
    state = tmp_path / "agent-host"
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(agent_host.__file__).resolve().parents[2]),
        "EOA_PG_DSN": "postgresql://stubbed",
        "EOA_AGENT_HOST_HOST": "127.0.0.1",
        "EOA_AGENT_HOST_PORT": "0",
        "EOA_AGENT_HOST_DIR": str(state),
    }
    events = state / "experiments" / "runs" / "t-1" / "events.jsonl"

    def worker_pid() -> int | None:
        if not events.is_file():
            return None
        for line in events.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event["event"] == "worker_start":
                pid: int = event["pid"]
                return pid
        return None

    def request_run(url: str) -> None:
        # The run is in flight when the agent host exits: its reply may never come.
        with contextlib.suppress(httpx.HTTPError):
            httpx.post(url + "/runs", json=run_config("t-1").to_json(), timeout=30)

    host = subprocess.Popen(
        [sys.executable, "-c", SERVING_HOST], env=env, stdout=subprocess.PIPE, text=True
    )
    pid = None
    try:
        assert host.stdout is not None
        serving = json.loads(line_within(host.stdout, LINE_WAIT_S))
        assert "port" in serving, serving
        with ThreadPoolExecutor(1) as pool:
            pool.submit(request_run, f"http://127.0.0.1:{serving['port']}")
            deadline = time.monotonic() + 10
            while (pid := worker_pid()) is None and time.monotonic() < deadline:
                time.sleep(0.05)
            assert pid is not None, "the run started no worker"
            assert process_exists(pid)
            host.send_signal(signal.SIGTERM)
            status = host.wait(timeout=10)
        assert status == 0
        assert json.loads(host.stdout.read()) == {"children_left": False}
        assert not process_exists(pid)
    finally:
        if host.poll() is None:
            host.kill()
        host.wait()
        host.stdout.close()
        if pid is not None and process_exists(pid):
            os.kill(pid, signal.SIGKILL)


# --- After a stop that gave up its wait (ticket #137) ---------------------------------------

# The bound on a wait of the tests below for another thread: reached only by a failing test.
WAIT_S = 5.0
# The bound of a wait that a test makes the agent host give up; the test waits it out for real.
GIVE_UP_S = 0.05
# The bound of a wait the test ends itself: above every other wait of that test.
NEVER_S = 8 * WAIT_S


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


class HeldPopen:
    """A `Popen` that tells the test it was entered, then returns when released."""

    def __init__(self) -> None:
        self.inside = threading.Event()
        self.release = threading.Event()
        self.made: list[StandInWorker] = []

    def __call__(self, *args: Any, **kwargs: Any) -> StandInWorker:
        self.inside.set()
        assert self.release.wait(NEVER_S)
        self.made.append(StandInWorker())
        return self.made[-1]


class TellsItsWaits(threading.Condition):
    """The condition of `Workers`; `waits` goes up each time a wait begins on it.

    The lock is held then and released only inside the wait, so a test that has taken `waits`
    knows the waiting thread is alive and will stay in that wait until it is notified.
    """

    def __init__(self, lock: threading.Lock) -> None:
        super().__init__(lock)
        self.waits = threading.Semaphore(0)

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.release()
        return super().wait(timeout)


def in_thread(call: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    """`call` in a daemon thread, and the list its result lands in; a hung one fails its test."""
    results: list[Any] = []
    thread = threading.Thread(target=lambda: results.append(call()), daemon=True)
    thread.start()
    return thread, results


def agent_with_a_start_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late_start_wait_s: float
) -> tuple[agent_host.AgentHost, HeldPopen, threading.Thread, list[Any]]:
    """An agent host with one run whose worker's `Popen` the test holds.

    Its first wait gives up after `GIVE_UP_S`. Both bounds are set on the objects, where the
    constructor arguments land: against an agent host without a second wait these tests then
    fail on what its stop does, not on an unknown argument.
    """
    popen = HeldPopen()
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    agent = agent_host.AgentHost(
        tmp_path / "agent-host",
        {},
        argv=lambda _run, _attempt: ["worker"],
        services=lambda: {"payments": "ok", "email": "ok"},
    )
    agent._workers.stop_wait_s = GIVE_UP_S
    agent.late_start_wait_s = late_start_wait_s
    body = json.dumps(run_config("late-1").to_json()).encode("utf-8")
    running, replies = in_thread(lambda: agent.run(body))
    assert popen.inside.wait(WAIT_S)
    return agent, popen, running, replies


def test_a_stop_that_gave_up_its_wait_returns_only_once_the_late_start_has_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ticket #137, AC1: the stop holds the agent host until the late start reaped its worker."""
    agent, popen, running, replies = agent_with_a_start_in_flight(tmp_path, monkeypatch, NEVER_S)
    told = TellsItsWaits(agent._workers._lock)
    monkeypatch.setattr(agent._workers, "_none_starting", told)

    def stop() -> list[bool]:
        agent.stop()
        # What the stop left behind it, read at its return.
        return [worker.dead for worker in popen.made]

    stopping, left = in_thread(stop)
    try:
        assert told.waits.acquire(timeout=WAIT_S), "the stop does not wait for the start"
        assert told.waits.acquire(timeout=WAIT_S), "the stop gave up and waits for nothing more"
        assert stopping.is_alive() and popen.made == []
    finally:
        popen.release.set()
    stopping.join(WAIT_S)
    running.join(WAIT_S)
    assert left == [[True]], "the stop returned before the late start had reaped its worker"
    assert [json.loads(reply[2])["status"] for reply in replies] == ["run_failed"]
    # The first wait's line, and no other: the second wait did not reach its bound.
    err = capsys.readouterr().err.splitlines()
    assert len(err) == 1 and err[0].startswith("workers: stop gave up its wait"), err


def test_a_stop_whose_second_wait_reaches_its_bound_says_so_in_one_line_and_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ticket #137, AC2: a `Popen` that does not return holds the agent host for the bound only."""
    agent, popen, running, _ = agent_with_a_start_in_flight(tmp_path, monkeypatch, GIVE_UP_S)
    stopping, _ = in_thread(agent.stop)
    stopping.join(WAIT_S)
    try:
        assert not stopping.is_alive(), "the stop waits without a bound for the late start"
        captured = capsys.readouterr().err
        assert captured.endswith("\n")
        err = captured.splitlines()
        assert len(err) == 2, err
        assert err[0].startswith("workers: stop gave up its wait") and err[0].endswith(": 1")
        assert err[1] == (
            "agent-host: stop gave up its second wait after 0.05 s for the starts in flight; "
            "starts not ended: 1; their workers can outlive the agent host"
        )
    finally:
        popen.release.set()
    running.join(WAIT_S)
    assert not running.is_alive()


def test_a_stop_whose_lines_cannot_be_written_still_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ticket #137, AC3: a closed standard error loses the two lines, not the stop."""
    agent, popen, running, _ = agent_with_a_start_in_flight(tmp_path, monkeypatch, GIVE_UP_S)

    class Closed:
        asked = 0

        def write(self, text: str) -> int:
            Closed.asked += 1
            raise ValueError("I/O operation on closed file")

    monkeypatch.setattr(sys, "stderr", Closed())
    stopping, returned = in_thread(lambda: agent.stop() or "returned")
    stopping.join(WAIT_S)
    popen.release.set()
    running.join(WAIT_S)
    assert returned == ["returned"]
    assert Closed.asked == 2


def test_a_stop_with_no_start_in_flight_waits_for_nothing_and_says_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ticket #137, AC4: neither wait is entered, whatever its bound."""
    agent = agent_host.AgentHost(tmp_path / "agent-host", {}, services=dict)
    agent._workers.stop_wait_s = NEVER_S
    agent.late_start_wait_s = NEVER_S
    told = TellsItsWaits(agent._workers._lock)
    monkeypatch.setattr(agent._workers, "_none_starting", told)
    stopping, _ = in_thread(agent.stop)
    stopping.join(WAIT_S)
    assert not stopping.is_alive()
    assert not told.waits.acquire(blocking=False), "a stop with no start in flight waited"
    assert capsys.readouterr().err == ""


def test_the_two_waits_of_a_stop_and_what_is_left_add_up_to_the_launcher_s_bound(
    tmp_path: Path,
) -> None:
    """Ticket #137, AC1: the whole stop fits between the launcher's SIGTERM and its SIGKILL.

    An equality, so that one of the four cannot change alone. `docker/tests/test_compose.py`
    holds the same sum against the grace period Compose gives the `agent-host` service.
    """
    assert min(agent_host.LATE_START_WAIT_S, agent_host.STOP_REST_S) > 0
    assert (
        supervisor.STOP_WAIT_S + agent_host.LATE_START_WAIT_S + agent_host.STOP_REST_S
        == launch.STOP_TIMEOUT_S
    )
    # An agent host has both bounds unless it is given others.
    agent = agent_host.AgentHost(tmp_path / "agent-host", {})
    assert agent._workers.stop_wait_s == supervisor.STOP_WAIT_S
    assert agent.late_start_wait_s == agent_host.LATE_START_WAIT_S
    given = agent_host.AgentHost(tmp_path / "agent-host", {}, late_start_wait_s=GIVE_UP_S)
    assert given.late_start_wait_s == GIVE_UP_S


class StandInServer:
    """The server of `serve`, without a socket: it stops serving at once, as on a SIGTERM."""

    server_address = ("127.0.0.1", 0)

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def serve_forever(self) -> None:
        agent_host._stop(signal.SIGTERM, None)

    def server_close(self) -> None:
        self.calls.append("server_close")


def serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop_error: Exception | None
) -> tuple[list[str], dict[str, str]]:
    """What `serve` needs to run in a test, and the calls it makes when it leaves.

    The checkpointer's `setup` is a stub (psycopg needs libpq), the server is the stand-in, no
    signal handler is installed in the test's process, and the stop of the agent is recorded,
    then raises `stop_error` when one is given.
    """
    calls: list[str] = []
    postgres = types.ModuleType("eoa.runtime.postgres")
    postgres.setup = lambda dsn: None
    postgres.ensure_intent_table = lambda dsn: None
    monkeypatch.setitem(sys.modules, "eoa.runtime.postgres", postgres)
    monkeypatch.setattr(agent_host, "make_server", lambda *args: StandInServer(calls))
    monkeypatch.setattr(agent_host.signal, "signal", lambda signum, handler: None)

    def stop(self: agent_host.AgentHost) -> None:
        calls.append("stop")
        if stop_error is not None:
            raise stop_error

    monkeypatch.setattr(agent_host.AgentHost, "stop", stop)
    env = {"EOA_PG_DSN": "postgresql://stubbed", "EOA_AGENT_HOST_DIR": str(tmp_path / "state")}
    return calls, env


def test_serve_stops_its_agent_then_closes_its_server_and_exits_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, env = serving(tmp_path, monkeypatch, None)
    with pytest.raises(SystemExit) as caught:
        agent_host.serve(env)
    assert caught.value.code == 0
    assert calls == ["stop", "server_close"]


def test_serve_creates_the_intent_table_beside_the_checkpointer_s_before_it_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ticket 4.3, AC9: the table exists before any run is served, so before any worker.

    Created by the agent host at its start, once, where the checkpointer's schema is: the
    server, through which every run and so every worker comes, is made only after both.
    """
    calls, env = serving(tmp_path, monkeypatch, None)
    postgres = sys.modules["eoa.runtime.postgres"]
    monkeypatch.setattr(postgres, "setup", lambda dsn: calls.append(f"setup {dsn}"))
    monkeypatch.setattr(
        postgres, "ensure_intent_table", lambda dsn: calls.append(f"intent table {dsn}")
    )

    def make_server(*args: Any) -> StandInServer:
        calls.append("server")
        return StandInServer(calls)

    monkeypatch.setattr(agent_host, "make_server", make_server)
    with pytest.raises(SystemExit):
        agent_host.serve(env)
    assert calls == [
        "setup postgresql://stubbed",
        "intent table postgresql://stubbed",
        "server",
        "stop",
        "server_close",
    ]


def test_serve_closes_its_server_when_the_stop_of_its_agent_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ticket #137, AC3: whatever error leaves the stop, the server is closed."""
    calls, env = serving(tmp_path, monkeypatch, OSError("the stop failed"))
    with pytest.raises(OSError, match="the stop failed"):
        agent_host.serve(env)
    assert calls == ["stop", "server_close"]


def test_the_agent_host_address() -> None:
    assert agent_host_url({"EOA_AGENT_HOST_URL": "http://127.0.0.1:9"}) == "http://127.0.0.1:9"
    assert agent_host_url({"EOA_LAUNCHER": "compose"}) == "http://agent-host:8003"
    assert agent_host.PORT == 8003
    with pytest.raises(LookupError, match="EOA_AGENT_HOST_URL"):
        agent_host_url({"EOA_LAUNCHER": "allinone"})


# --- The launcher of the all-in-one mode --------------------------------------------------

FAKE_HOST = """
import http.server, json, os
class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"status": "ok"}).encode()
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
server = http.server.HTTPServer(
    (os.environ["EOA_AGENT_HOST_HOST"], int(os.environ["EOA_AGENT_HOST_PORT"])), Health)
server.serve_forever()
"""


def test_launch_runs_the_command_beside_a_healthy_agent_host_then_stops_it(tmp_path: Path) -> None:
    seen = tmp_path / "seen.json"
    command = [
        sys.executable,
        "-c",
        "import json, os, sys, urllib.request;"
        "url = os.environ['EOA_AGENT_HOST_URL'];"
        "health = urllib.request.urlopen(url + '/health').status;"
        f"open({str(seen)!r}, 'w').write(json.dumps([url, health]));"
        "sys.exit(7)",
    ]
    env = {**os.environ, "EOA_AGENT_HOST_PORT": "0"}
    env.pop("EOA_AGENT_HOST_URL", None)
    status = launch.launch(command, env, argv=[sys.executable, "-c", FAKE_HOST], port=free_port())
    assert status == 7
    url, health = json.loads(seen.read_text(encoding="utf-8"))
    assert url.startswith("http://127.0.0.1:") and health == 200


def test_launch_fails_before_the_command_when_the_agent_host_dies(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    command = [sys.executable, "-c", f"open({str(marker)!r}, 'w')"]
    status = launch.launch(
        command,
        dict(os.environ),
        argv=[sys.executable, "-c", "raise SystemExit(2)"],
        port=free_port(),
    )
    assert status == 1
    assert not marker.exists()


def test_launch_runs_the_agent_host_module_by_default() -> None:
    assert launch.agent_host_argv()[1:] == ["-m", "eoa.runtime.agent_host"]


def free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port
