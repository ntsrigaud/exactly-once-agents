"""The supervisor: starts a run's worker, restarts it when it dies, records it (plan Section 4.2).

`supervise` starts the worker as a child process (attempt 0). When the worker dies (SIGKILL at a
crash point, or any other non-zero exit), the supervisor reaps it, records the crash, and starts
the next attempt, which resumes the thread (`eoa.runtime.worker.resume_mode`), at most
`MAX_RESTARTS` times: the re-queue of a hosted agent server. A worker past `WORKER_TIMEOUT_S` is
killed and reaped, and fails the run. Every child is reaped before `supervise` returns. The
workers start through `Workers`, which the agent host shares between its runs: its `stop` kills
and reaps every live worker and starts no more, and each run it stops fails.

`events.jsonl` (ADR 0005, Section 5) gets one JSON object per line, each with `ts` (ISO 8601,
UTC), `run_id` and `event`:

- `run_start`: the seven fields a `RunConfig` always had, and never the run's input
  (`amount_cents` and `recipient`, ADR 0005, amended 2026-12-26): a recipient's address is
  personal information, and this file is kept in the agent host's run directory.
- `worker_start`: `attempt`, `resume` (`start`, `invoke_none` or `resubmit`: how the attempt
  enters the thread, below; `null` when the supervisor could not read the thread), `pid`.
- `crash`: `attempt`, `exit` (the exit status, negative for a signal), `signal` (its name or
  `null`), and the crash point the worker reported, `point`, `node` and `occurrence` (`null`
  without one).
- `restart`: `attempt` (the next one), `restarts`, `resume`.
- `run_complete`: `restarts`.
- `run_failed`: `restarts`, `reason` (`timeout`, `restart limit` or `stopped`).

Each worker's stdout and stderr go to `<log_dir>/<run_id>-<attempt>.log`.

**The `resume` field** says what the worker does (ADR 0007, Section 3, the worker's
re-submission rule): `invoke_none` when the thread holds a checkpoint, `resubmit` when it holds
none, whatever the durability. The supervisor writes its events before the worker decides, so it
asks the same question itself, of the same checkpointer, with the worker's own test
(`holds_checkpoint`, by default `checkpoint_probe`): once per restart, after the dead worker is
reaped and before the next one starts. Attempt 0 is `start` and asks nothing.

The worker's own read decides what the worker does, and its last line says the mode it used.
The events carry the supervisor's read. A thread has one worker at a time and the supervisor is
the one that starts it, so the two reads agree in every cell of the matrix: once a thread holds
a checkpoint both find it, and a thread nothing wrote to is empty for both. They can differ in
one case, outside the matrix: a killed worker is reaped, but a statement it had already sent can
still be committed by its Postgres backend after the reap. On a thread that held no checkpoint,
the probe can then read none (`resubmit` in the events) and the worker, a moment later, the
first one (`invoke_none`). The worker follows the rule; only the event is wrong.

**An error of the probe** (Postgres not reachable at a restart, or its bounds reached) does not
fail the run and is not raised to the caller. The supervisor does not write a `resume` it does
not know: the restart's two events carry `resume` `null`, one line on standard error says what
the error was (`report`), and the worker starts as usual and decides by its own read. A worker
that cannot reach Postgres either exits with an error and is restarted, so with Postgres away
for good the run ends `run_failed`, reason `restart limit`, as it did when the supervisor
asked nothing (v0.1.0); with Postgres back, the run goes on. Either way the run has its end
event and the agent host its reply (ADR 0005, Section 4).

That holds for the errors that say the checkpointer could not be reached or read
(`checkpointer_errors`: the socket's `OSError` and psycopg's `Error`), and for no other. An
error of the probe's own code, or of a probe built without `EOA_PG_DSN`, is raised unchanged
by `restart_resume` and leaves `supervise`: it is a fault of this program, not a state of
Postgres, and a `null` would let the run go on over it. It is raised between two workers, so
every child is reaped and none is started; the run's events end at the `crash`, with no end
event. In the agent host the request's thread ends by it: the run's slot is given back, the
connection closes without a reply, which stops the harness on that run, and the agent host
serves its other requests as before.

**The probe's bounds.** The probe runs between two workers, where `WORKER_TIMEOUT_S` covers
nothing, so its connection has its own: `PROBE_CONNECT_TIMEOUT_S` for the connect and
`PROBE_STATEMENT_TIMEOUT_S` for each statement of the read, which the server keeps
(`statement_timeout`). A bound that is reached is an error of the probe, above. The probe is
called under no lock of `Workers` and is no start in flight, so a stop does not wait for it.
"""

from __future__ import annotations

import contextlib
import json
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from eoa.runtime.worker import resume_mode
from eoa.services.contract import EVENTS, RunConfig, check_run_id

MAX_RESTARTS = 3
WORKER_TIMEOUT_S = 60.0
# How long `Workers.stop` waits for the starts in flight before it gives the wait up (ticket
# #132). From below: a start in flight is one `Popen`, a fork and an exec, which takes
# milliseconds, so a start that has not ended after seconds is not going to. From above: what
# stops the agent host sends SIGTERM, then SIGKILL 10 s later (`launch.STOP_TIMEOUT_S`, and
# the `stop_grace_period` of the `agent-host` service in `deploy/compose.yaml`); the kill and
# the reap of the live workers must run before that SIGKILL. The agent host spends the rest on
# a second wait, for the starts this one gave up on (`agent_host.LATE_START_WAIT_S`, where the
# sum is stated; ticket #137).
STOP_WAIT_S = 5.0
# The bounds of the probe's connection (`checkpoint_probe`), which no other bound covers: the
# probe runs in the supervisor, between two workers. The connect: libpq's `connect_timeout`, in
# whole seconds, the value the services and the harness give their own connections. Each
# statement of the read: the server's `statement_timeout`. From below, the read is the latest
# checkpoint of one thread, by its key: milliseconds. From above, a probe holds its run's slot,
# so a connect and a statement at their bounds stay well under what one worker may take
# (`WORKER_TIMEOUT_S`). Neither bounds a connection that goes silent after the connect: the
# server's timeout cannot end a statement whose server is out of reach, and TCP then decides.
PROBE_CONNECT_TIMEOUT_S = 5
PROBE_STATEMENT_TIMEOUT_S = 10.0

WorkerArgv = Callable[[RunConfig, int], list[str]]
HoldsCheckpoint = Callable[[str], bool]
"""`holds_checkpoint(run_id)`: whether the run's thread holds a checkpoint now."""


def checkpoint_probe(env: Mapping[str, str]) -> HoldsCheckpoint:
    """The probe of the checkpointer the workers of `env` use: the database `EOA_PG_DSN` names.

    Nothing is read, and psycopg is not imported, until the probe is called: at a restart.
    Its connection is bounded by `PROBE_CONNECT_TIMEOUT_S` and `PROBE_STATEMENT_TIMEOUT_S`.
    """

    def holds(run_id: str) -> bool:
        dsn = env.get("EOA_PG_DSN")
        if not dsn:
            raise RuntimeError(
                "supervisor: EOA_PG_DSN must name the checkpointer's Postgres database, to learn"
                f" how the restarted worker of run {run_id} enters its thread"
            )
        # psycopg needs libpq: imported only to ask, so the unit tests load this module without.
        from eoa.runtime.postgres import thread_holds_checkpoint

        return thread_holds_checkpoint(
            dsn,
            run_id,
            connect_timeout_s=PROBE_CONNECT_TIMEOUT_S,
            statement_timeout_s=PROBE_STATEMENT_TIMEOUT_S,
        )

    return holds


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class Events:
    """The run's `events.jsonl`, appended one event per line."""

    def __init__(self, path: Path, run_id: str, clock: Callable[[], str] = utc_now) -> None:
        self.path = path
        self.run_id = check_run_id(run_id)
        self._clock = clock
        self._lock = threading.Lock()

    def emit(self, event: str, **fields: Any) -> dict[str, Any]:
        if event not in EVENTS:
            raise ValueError(f"event {event!r} is not one of {EVENTS}")
        record = {"ts": self._clock(), "run_id": self.run_id, "event": event, **fields}
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(record) + "\n")
        return record


def read_events(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def worker_argv(config: RunConfig, attempt: int) -> list[str]:
    """The command of the run's worker, attempt `attempt`.

    It carries the whole `RunConfig`, the run's input included when it has one, and it is the
    same for every attempt but for the attempt's number (ADR 0005, amended 2026-12-26): the
    command line is where the input is readable while the worker lives (ADR 0012, Section 8).
    """
    return [sys.executable, "-m", "eoa.runtime.worker", json.dumps(config.to_json()), str(attempt)]


def report(line: str) -> None:
    """Write `line` to standard error: what a stop gave up, or the error of a probe.

    A standard error that cannot be written to (closed: `ValueError`; its descriptor gone or
    its reader gone: `OSError`) loses the line and nothing else: the stop that reports goes on
    to kill, reap and close what it has to (ticket #137). Any other error is raised.
    """
    with contextlib.suppress(OSError, ValueError):
        print(line, file=sys.stderr, flush=True)


class Workers:
    """The live workers of an agent host: `stop` kills and reaps them, and starts no more.

    Once `stop` has returned, none starts, and no worker of this set is alive, unless `stop`
    gave up its wait (below). `start` runs `Popen` outside the lock, so the starts of two runs
    do not wait for each other's fork and exec (ticket #72). What the lock guards instead is
    the set of the starts between their `stopped` check and the entry of their worker in the
    live set, `_starting`: a `stop` sets `stopped`, then waits until that set is empty before
    it reads the live set. A start is therefore either refused by `stopped`, or in `_starting`
    before the `stop` took the lock, and then its worker is in the live set the `stop` reads.

    That wait is bounded by `stop_wait_s`, `STOP_WAIT_S` (5 s) unless given, so that a start
    that never ends cannot hang the shutdown (ticket #132). When the bound is reached, `stop`
    writes one line to standard error with the number of starts that had not ended, kills and
    reaps the workers of the live set all the same, and returns. A start that ends after that
    kills and reaps its own worker, which enters no set. A worker can then outlive a `stop`
    that has returned, by no more than the time its start takes to end, and only while this
    process lives to end that start.

    So that the process does live that long, a late start stays in `_starting` until it has
    killed and reaped its worker, and `wait_for_late_starts` waits, within a bound of its
    caller, until that set is empty (ticket #137). The agent host calls it after `stop` and
    before it exits. A start still counted at that second bound is one whose `Popen` has not
    returned, or whose worker is not yet reaped: when the process then exits, the thread of
    that start ends with it, and the worker, made by then or a moment later, is killed by
    nothing. No wait from inside the process closes that: the start is in a system call that
    cannot be cancelled, the worker has no pid yet to signal, and what stops the process
    kills it soon after anyway.

    One window stays open (the review of PR #130): an exception delivered to the starting
    thread inside the `finally` of `start`, before it takes the lock or once it has released
    it. Before the lock, the start stays in `_starting`, so a `stop` waits out its bound and
    reports that start, as the second wait does, and a worker `Popen` made is in no set:
    nothing kills it. After the lock, a late start's worker is not killed either. Only an
    asynchronous exception lands there, and Python delivers those to the main thread, where
    no `start` runs.
    """

    def __init__(self, stop_wait_s: float = STOP_WAIT_S) -> None:
        self.stop_wait_s = stop_wait_s
        self._lock = threading.Lock()
        self._none_starting = threading.Condition(self._lock)
        self._live: set[subprocess.Popen[bytes]] = set()
        self._starting: set[object] = set()
        # Set by the first `stop` in the lock hold in which it reads the live set: a worker
        # that reaches the live set later would be read by no `stop`.
        self._live_read = False
        self.stopped = False

    def start(
        self, args: list[str], out: IO[bytes], env: Mapping[str, str]
    ) -> subprocess.Popen[bytes] | None:
        """The started worker, or `None` once `stop` was called.

        A worker whose `Popen` was in flight when `stop` was called is returned, and is killed
        and reaped in one of two ways. When its start ends within the bound of `stop`, it is
        in the live set that `stop` reads, so that `stop` kills and reaps it: the caller may
        get the worker back before or after that. When its start ends after `stop` gave up its
        wait and read the live set, this start kills and reaps the worker itself before it
        returns it, and the worker enters no set: the caller gets a dead worker, whose `wait`
        returns its status and whose `reaped` takes nothing out.
        """
        this_start = object()
        worker: subprocess.Popen[bytes] | None = None
        late = False
        try:
            with self._lock:
                if self.stopped:
                    return None
                self._starting.add(this_start)
            worker = subprocess.Popen(args, stdout=out, stderr=subprocess.STDOUT, env=dict(env))
        finally:
            # However the start ends, `Popen` raising and an interrupt right after the `add`
            # included: a `stop` must not wait for a start that has ended. The `add` is inside
            # the `try` and the `discard` needs no record that it ran, so no instruction lies
            # between entering `_starting` and the guarantee of leaving it; a refused start
            # discards nothing. The worker enters the live set in the lock hold that takes its
            # start out of `_starting`, so a `stop` never reads the live set between the two.
            # Once a `stop` has read the live set, no `stop` would find the worker there: this
            # start is then late, and kills and reaps its worker itself, outside the lock. It
            # stays in `_starting` until that reap is over, so that `wait_for_late_starts`
            # holds the process back until the worker is dead (ticket #137).
            with self._lock:
                late = worker is not None and self._live_read
                if worker is not None and not late:
                    self._live.add(worker)
                if not late:
                    self._starting.discard(this_start)
                    self._none_starting.notify_all()
            if worker is not None and late:
                try:
                    worker.kill()
                    worker.wait()
                finally:
                    with self._lock:
                        self._starting.discard(this_start)
                        self._none_starting.notify_all()
        return worker

    def reaped(self, worker: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._live.discard(worker)

    def stop(self) -> None:
        """Kill every live worker, from Python, and wait for each one.

        Waits first, at most `stop_wait_s`, for the starts in flight, whose workers it then
        finds in the live set. The first `stop` to find starts still in flight at the bound
        says how many on standard error, in one line; each of them is then a late start (see
        `start`). A `stop` after the first one that read the live set does not wait again.
        A line that cannot be written (`report`) is lost: the kill and the reap run all the
        same, and the `stop` returns without that error (ticket #137).
        """
        unended = 0
        with self._lock:
            self.stopped = True
            if not self._live_read:
                # `wait_for` reads the predicate under the lock after every wake-up and keeps
                # one deadline on the monotonic clock: a wake-up with a start still in flight
                # neither ends the wait nor starts the bound again.
                self._none_starting.wait_for(lambda: not self._starting, self.stop_wait_s)
            if not self._live_read:
                # Read in the lock hold that reads the live set: a start that ends at the
                # deadline is either out of `_starting` here, with its worker in `live`, or
                # counted here, and then finds `_live_read` set.
                unended = len(self._starting)
                self._live_read = True
            live = list(self._live)
        try:
            if unended:
                report(
                    f"workers: stop gave up its wait after {self.stop_wait_s:g} s for the "
                    f"starts in flight; starts not ended: {unended}"
                )
        finally:
            for worker in live:
                worker.kill()
            for worker in live:
                worker.wait()

    def wait_for_late_starts(self, wait_s: float) -> int:
        """How many starts have not ended after a wait of at most `wait_s` for them: 0 or more.

        For the caller of a `stop`, after it and before the process exits (ticket #137). A
        start is counted from its `stopped` check until its worker is in the live set or, for
        a start that ended after `stop` gave up, until it has killed and reaped that worker.
        With none in flight, which is every stop whose wait was not given up, it returns 0 at
        once. It writes nothing: the line of a bound that is reached is the caller's. One
        deadline holds for the whole wait, as in `stop`.
        """
        with self._lock:
            self._none_starting.wait_for(lambda: not self._starting, wait_s)
            return len(self._starting)


@dataclass(frozen=True)
class Outcome:
    """The agent host's reply to a run request (ADR 0005, Section 4)."""

    run_id: str
    status: str
    restarts: int

    def to_json(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "status": self.status, "restarts": self.restarts}


def crash_report(log: Path) -> dict[str, Any]:
    """The crash point a dead worker reported (`crashpoints.crash`), `null`s without one."""
    report: dict[str, Any] = {"point": None, "node": None, "occurrence": None}
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and "crashpoint" in data:
            report = {
                "point": data["crashpoint"],
                "node": data.get("node"),
                "occurrence": data.get("occurrence"),
            }
    return report


def signal_name(status: int) -> str | None:
    return signal.Signals(-status).name if status < 0 else None


def checkpointer_errors() -> tuple[type[BaseException], ...]:
    """The errors of a probe that say the checkpointer could not be reached or read.

    - `OSError`: the socket's own errors (refused, reset, no route, `TimeoutError`).
    - `psycopg.Error`: every error psycopg raises, which are the database's and the
      connection's: a connect that fails or passes its bound, a statement the server ended at
      its bound (`QueryCanceled`), a connection lost, an address it cannot read, a table that
      is not there.

    psycopg needs libpq and this module loads without it, so psycopg is not imported here: its
    `Error` is read from the modules already loaded. An error of psycopg can only be raised
    once psycopg is loaded, so without it the socket's errors are all there is to catch.
    """
    database_error = getattr(sys.modules.get("psycopg"), "Error", None)
    if isinstance(database_error, type) and issubclass(database_error, Exception):
        return (OSError, database_error)
    return (OSError,)


def restart_resume(run_id: str, attempt: int, holds_checkpoint: HoldsCheckpoint) -> str | None:
    """The `resume` of the events of the restart that starts `attempt`; `None` when unknown.

    An error of the probe that says the checkpointer could not be reached or read
    (`checkpointer_errors`) is caught here, said on standard error in one line, and answered
    with `None`: the supervisor asks only to write its events, and the worker asks again for
    itself, so a Postgres that is away must not end a run the worker may still finish, nor
    leave it without its end event (see the module docstring). Nothing is hidden by it: the
    events say `null`, the line says why, and a Postgres that stays away fails the workers.

    Any other error is raised unchanged: an error of the probe's own code (a `TypeError`), or
    the `RuntimeError` of a probe built without `EOA_PG_DSN`, which the agent host refuses to
    start without. It is no state of Postgres, the worker's read would not correct it, and a
    `null` would hide it behind a run that goes on. The caller is `supervise`, between two
    workers: the dead one is reaped and no other has started, so the error leaves nothing
    running (see the module docstring for what the agent host makes of it).
    """
    try:
        held = holds_checkpoint(run_id)
    except checkpointer_errors() as error:
        report(
            f"supervisor: run {run_id}: could not read what the thread holds before attempt "
            f"{attempt}: {error!r}; its restart and worker_start events carry resume null, and "
            "the worker decides by its own read"
        )
        return None
    return resume_mode(attempt, held)


def supervise(
    config: RunConfig,
    events: Events,
    log_dir: Path,
    env: Mapping[str, str],
    *,
    argv: WorkerArgv = worker_argv,
    max_restarts: int = MAX_RESTARTS,
    timeout_s: float = WORKER_TIMEOUT_S,
    workers: Workers | None = None,
    holds_checkpoint: HoldsCheckpoint | None = None,
) -> Outcome:
    """Run `config` to its end through its workers; every child is reaped on return.

    `holds_checkpoint` tells, at each restart, what the run's thread holds, for the `resume`
    field of the restart's events; without one it is `checkpoint_probe(env)`. When it cannot
    reach or read the checkpointer, that field is `null` and the run goes on; any other error
    it raises is raised from here, with every child reaped (`restart_resume`).
    """
    run_id = config.run_id
    workers = workers or Workers()
    holds_checkpoint = holds_checkpoint or checkpoint_probe(env)
    log_dir.mkdir(parents=True, exist_ok=True)
    # Never the run's input: the events are kept, and a recipient is personal information.
    events.emit("run_start", **config.without_input())
    restarts = 0
    attempt = 0
    resume: str | None = resume_mode(attempt, False)
    while True:
        log = log_dir / f"{run_id}-{attempt}.log"
        with log.open("wb") as out:
            worker = workers.start(argv(config, attempt), out, env)
            if worker is None:
                events.emit("run_failed", restarts=restarts, reason="stopped")
                return Outcome(run_id, "run_failed", restarts)
            events.emit("worker_start", attempt=attempt, resume=resume, pid=worker.pid)
            try:
                status = worker.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
                events.emit("run_failed", restarts=restarts, reason="timeout")
                return Outcome(run_id, "run_failed", restarts)
            finally:
                workers.reaped(worker)
        if status == 0:
            events.emit("run_complete", restarts=restarts)
            return Outcome(run_id, "run_complete", restarts)
        if workers.stopped:
            events.emit("run_failed", restarts=restarts, reason="stopped")
            return Outcome(run_id, "run_failed", restarts)
        events.emit(
            "crash", attempt=attempt, exit=status, signal=signal_name(status), **crash_report(log)
        )
        if restarts == max_restarts:
            events.emit("run_failed", restarts=restarts, reason="restart limit")
            return Outcome(run_id, "run_failed", restarts)
        restarts += 1
        attempt += 1
        # The dead worker is reaped and the next has not started: what the thread holds now is
        # what the next worker will find. One answer for the restart's two events, or `None`
        # for both when the question failed.
        resume = restart_resume(run_id, attempt, holds_checkpoint)
        events.emit("restart", attempt=attempt, restarts=restarts, resume=resume)
