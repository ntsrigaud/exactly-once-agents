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

- `run_start`: the run's `RunConfig` fields.
- `worker_start`: `attempt`, `resume` (`start`, `invoke_none` or `resubmit`), `pid`.
- `crash`: `attempt`, `exit` (the exit status, negative for a signal), `signal` (its name or
  `null`), and the crash point the worker reported, `point`, `node` and `occurrence` (`null`
  without one).
- `restart`: `attempt` (the next one), `restarts`, `resume`.
- `run_complete`: `restarts`.
- `run_failed`: `restarts`, `reason` (`timeout`, `restart limit` or `stopped`).

Each worker's stdout and stderr go to `<log_dir>/<run_id>-<attempt>.log`.
"""

from __future__ import annotations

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

WorkerArgv = Callable[[RunConfig, int], list[str]]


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
    """The command of the run's worker, attempt `attempt`."""
    return [sys.executable, "-m", "eoa.runtime.worker", json.dumps(config.to_json()), str(attempt)]


class Workers:
    """The live workers of an agent host: `stop` kills and reaps them, and starts no more.

    Once `stop` has returned, no worker of this set is alive, and none starts. `start` runs
    `Popen` outside the lock, so the starts of two runs do not wait for each other's fork and
    exec (ticket #72). What the lock guards instead is the set of the starts between their
    `stopped` check and the entry of their worker in the live set, `_starting`: a `stop` sets
    `stopped`, then waits until that set is empty before it reads the live set. A start is
    therefore either refused by `stopped`, or in `_starting` before the `stop` took the lock,
    and then its worker is in the live set the `stop` reads.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._none_starting = threading.Condition(self._lock)
        self._live: set[subprocess.Popen[bytes]] = set()
        self._starting: set[object] = set()
        self.stopped = False

    def start(
        self, args: list[str], out: IO[bytes], env: Mapping[str, str]
    ) -> subprocess.Popen[bytes] | None:
        """The started worker, or `None` once `stop` was called.

        A worker whose `Popen` was in flight when `stop` was called is in the live set that
        `stop` reads, so that `stop` kills and reaps it: the caller may get the worker back
        before or after that.
        """
        this_start = object()
        worker: subprocess.Popen[bytes] | None = None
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
            with self._lock:
                if worker is not None:
                    self._live.add(worker)
                self._starting.discard(this_start)
                self._none_starting.notify_all()
        return worker

    def reaped(self, worker: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._live.discard(worker)

    def stop(self) -> None:
        """Kill every live worker, from Python, and wait for each one."""
        with self._lock:
            self.stopped = True
            while self._starting:
                self._none_starting.wait()
            live = list(self._live)
        for worker in live:
            worker.kill()
        for worker in live:
            worker.wait()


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
) -> Outcome:
    """Run `config` to its end through its workers; every child is reaped on return."""
    run_id = config.run_id
    workers = workers or Workers()
    log_dir.mkdir(parents=True, exist_ok=True)
    events.emit("run_start", **config.to_json())
    restarts = 0
    attempt = 0
    while True:
        log = log_dir / f"{run_id}-{attempt}.log"
        with log.open("wb") as out:
            worker = workers.start(argv(config, attempt), out, env)
            if worker is None:
                events.emit("run_failed", restarts=restarts, reason="stopped")
                return Outcome(run_id, "run_failed", restarts)
            events.emit(
                "worker_start", attempt=attempt, resume=resume_mode(config, attempt), pid=worker.pid
            )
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
        events.emit(
            "restart", attempt=attempt, restarts=restarts, resume=resume_mode(config, attempt)
        )
