"""Unit tests of the worker crash points T2, T4, T5 and T6 (ticket 2.3, AC1).

W1 runs on an in-memory checkpointer with in-process tool doubles. The crash is replaced by a
`die` that takes a snapshot of what was durable at that instant (the effects, the thread's saved
checkpoints and the writes saved on them) and raises `Died`, so each test sees the state a
SIGKILL at that point would leave. The real SIGKILL runs in `tests/integration/test_crashpoints.py`.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.memory import InMemorySaver

from eoa.runtime.crashpoints import TOOL_NODES, CrashPoints, CrashPointSaver
from eoa.runtime.worker import run
from eoa.services.contract import RunConfig
from eoa.workloads import w1

DURABILITIES = ("exit", "async", "sync")
DELAY_S = 0.3
# The code under test, for a child Python: pytest's `pythonpath` does not reach it.
SRC = Path(__file__).resolve().parents[3] / "src"


class Died(BaseException):
    """Raised by the test's `die`: unwinds the run as no `except Exception` can catch."""


class MemoryCrashSaver(CrashPointSaver, InMemorySaver):
    """The in-memory checkpointer with the crash points' hooks."""


class SlowCheckpointSaver(MemoryCrashSaver):
    """Every checkpoint lands `DELAY_S` late: forces the start-checkpoint race under `async`."""

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        time.sleep(DELAY_S)
        return super().put(config, checkpoint, metadata, new_versions)


class SlowWritesSaver(MemoryCrashSaver):
    """Every task's writes land `DELAY_S` late: the super-step checkpoint could pass them."""

    def put_writes(
        self, config: RunnableConfig, writes: Any, task_id: str, task_path: str = ""
    ) -> None:
        time.sleep(DELAY_S)
        super().put_writes(config, writes, task_id, task_path)


class Recorder:
    """The tools: each call that returns is one recorded effect."""

    def __init__(self) -> None:
        self.effects: list[str] = []
        self.lock = threading.Lock()

    def charge(self, run_id: str, amount_cents: int) -> int:
        with self.lock:
            self.effects.append(w1.CHARGE_EFFECT)
            return len(self.effects)

    def notify(self, run_id: str, to: str, subject: str, body: str) -> int:
        with self.lock:
            self.effects.append(w1.EMAIL_EFFECT)
            return len(self.effects)


@dataclass
class Death:
    """What was durable when the worker died."""

    point: str
    node: str
    occurrence: int
    effects: list[str]
    steps: list[int]
    # The nodes whose writes are saved, by the step of the checkpoint they hang on.
    writes: dict[int, set[str]]


WRITE_CHANNEL = {"plan": "messages", "charge": "charge_id", "notify": "email_id", "done": "done"}


def durable(saver: InMemorySaver, run_id: str) -> tuple[list[int], dict[int, set[str]]]:
    steps: list[int] = []
    writes: dict[int, set[str]] = {}
    for saved in saver.list({"configurable": {"thread_id": run_id}}):
        step = saved.metadata["step"] if saved.metadata else None
        assert isinstance(step, int)
        steps.append(step)
        channels = {channel for _, channel, _ in saved.pending_writes or []}
        writes[step] = {node for node, channel in WRITE_CHANNEL.items() if channel in channels}
    return sorted(steps), writes


class StandIn:
    """The test's `die`: the first call takes the crash's snapshot, every call raises `Died`."""

    def __init__(self, saver: InMemorySaver, recorder: Recorder, run_id: str) -> None:
        self.saver = saver
        self.recorder = recorder
        self.run_id = run_id
        self.deaths: list[Death] = []
        self.calls: list[tuple[str, str, int]] = []
        # One thread at a time, as `crash` with `_DYING`: under `async` the loop's thread dies
        # again while the save thread still takes its snapshot, and would record a second death.
        self.dying = threading.Lock()

    def __call__(self, point: str, node: str, count: int) -> None:
        # The first call is the crash; the loop's thread may die again where it already died.
        with self.dying:
            self.calls.append((point, node, count))
            if not self.deaths:
                with self.recorder.lock:
                    effects = list(self.recorder.effects)
                steps, writes = durable(self.saver, self.run_id)
                self.deaths.append(Death(point, node, count, effects, steps, writes))
        raise Died


def crash_run(
    durability: str, fault: str, occurrence: int = 1, saver: MemoryCrashSaver | None = None
) -> Death:
    """Run W1 as attempt 0 of a run with `fault`; return the snapshot taken where it died."""
    config = RunConfig(
        run_id=f"u-{durability}-{fault}-{occurrence}",
        durability=durability,
        fault=fault,
        occurrence=occurrence,
    )
    saver = saver if saver is not None else MemoryCrashSaver()
    recorder = Recorder()
    die = StandIn(saver, recorder, config.run_id)
    with pytest.raises(Died):
        run(config, 0, saver, w1.Tools(charge=recorder.charge, notify=recorder.notify), die=die)
    assert len(die.deaths) == 1, die.deaths
    assert set(die.calls) == {die.calls[0]}, die.calls
    return die.deaths[0]


# --- The stand-in: two threads die, one death ---------------------------------------------------


class MeetingSaver(MemoryCrashSaver):
    """A snapshot two threads can be in at once: each waits in it for the other, `DELAY_S`."""

    def __init__(self) -> None:
        super().__init__()
        self.meeting = threading.Barrier(2)
        self.entered = threading.Event()

    def list(self, config: RunnableConfig | None, **kwargs: Any) -> Iterator[CheckpointTuple]:
        self.entered.set()
        # Alone in the snapshot, the wait ends after `DELAY_S` and the barrier stays broken.
        with contextlib.suppress(threading.BrokenBarrierError):
            self.meeting.wait(DELAY_S)
        return super().list(config, **kwargs)


def test_two_threads_meeting_in_the_stand_in_record_one_death() -> None:
    # Under `async` the save thread and the loop's thread can both be in `die` (#122): the second
    # enters while the first takes its snapshot, and must not record a death of its own.
    saver = MeetingSaver()
    die = StandIn(saver, Recorder(), "u-meeting")

    def dying() -> None:
        with pytest.raises(Died):
            die("T6", "charge", 1)

    first = threading.Thread(target=dying)
    second = threading.Thread(target=dying)
    first.start()
    assert saver.entered.wait(10.0)
    second.start()
    first.join(10.0)
    second.join(10.0)
    assert not first.is_alive()
    assert not second.is_alive()
    assert die.calls == [("T6", "charge", 1)] * 2
    assert len(die.deaths) == 1, die.deaths


# --- CrashPoints: which crossing dies ---------------------------------------------------------


def test_the_selected_occurrence_of_the_point_dies_and_no_other_crossing() -> None:
    fired: list[tuple[str, str, int]] = []
    points = CrashPoints("T4", 2, die=lambda *crossing: fired.append(crossing))
    points.cross("T2", "charge")
    points.cross("T4", "charge")
    points.cross("T2", "notify")
    assert fired == []
    points.cross("T4", "notify")
    assert fired == [("T4", "notify", 2)]
    points.cross("T4", "notify")
    points.cross("T4", "charge")
    assert fired == [("T4", "notify", 2)]


@pytest.mark.parametrize("fault", ["none", "T3"])
def test_a_run_without_a_worker_fault_never_dies(fault: str) -> None:
    fired: list[tuple[str, str, int]] = []
    points = CrashPoints(fault, 1, die=lambda *crossing: fired.append(crossing))
    for point in ("T2", "T4", "T5", "T6"):
        points.cross(point, "charge")
    assert fired == []


def test_a_restarted_worker_is_disarmed() -> None:
    fired: list[tuple[str, str, int]] = []
    points = CrashPoints("T4", 1, armed=False, die=lambda *crossing: fired.append(crossing))
    points.cross("T4", "charge")
    assert fired == []
    assert not points.fires_next("T4")


def test_only_the_worker_points_are_crossed() -> None:
    points = CrashPoints("T4", 1)
    for point in ("T1", "T3", "L", "none"):
        with pytest.raises(ValueError, match=point):
            points.cross(point, "charge")


def test_the_crash_points_sit_in_w1s_tool_nodes() -> None:
    assert TOOL_NODES == ("charge", "notify")


# A worker whose SIGKILL lands late: while it lands, a second thread dies where the first did.
SECOND_DEATH = """
import os, threading
from eoa.runtime import crashpoints
kill = os.kill
def late_kill(pid, sig):
    if threading.current_thread() is threading.main_thread():
        second = threading.Thread(target=crashpoints.crash, args=("T6", "charge", 1))
        second.start()
        second.join(1.0)
    kill(pid, sig)
os.kill = late_kill
crashpoints.crash("T6", "charge", 1)
"""


def test_a_second_thread_dying_where_the_first_died_reports_no_second_crash() -> None:
    # The supervisor reads the crash from the worker's log; two reports could interleave.
    result = subprocess.run(
        [sys.executable, "-c", SECOND_DEATH],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env={**os.environ, "PYTHONPATH": str(SRC)},
    )
    assert result.returncode == -signal.SIGKILL, result
    assert result.stdout.splitlines() == [
        json.dumps({"crashpoint": "T6", "node": "charge", "occurrence": 1})
    ]


# --- Where each point sits in a run of W1 -----------------------------------------------------


@pytest.mark.parametrize("durability", DURABILITIES)
@pytest.mark.parametrize(("occurrence", "node"), [(1, "charge"), (2, "notify")])
def test_t2_dies_before_the_tool_call(durability: str, occurrence: int, node: str) -> None:
    death = crash_run(durability, "T2", occurrence)
    assert (death.point, death.node, death.occurrence) == ("T2", node, occurrence)
    assert death.effects == list(w1.EXPECTED_EFFECTS)[: occurrence - 1]


@pytest.mark.parametrize("durability", DURABILITIES)
@pytest.mark.parametrize(("occurrence", "node"), [(1, "charge"), (2, "notify")])
def test_t4_dies_after_the_tool_call_before_the_node_returns(
    durability: str, occurrence: int, node: str
) -> None:
    death = crash_run(durability, "T4", occurrence)
    assert (death.point, death.node, death.occurrence) == ("T4", node, occurrence)
    assert death.effects == list(w1.EXPECTED_EFFECTS)[:occurrence]
    step = w1.PLAN_STEP + occurrence  # the step the tool node runs in
    if durability == "exit":
        assert death.steps == []
    else:
        # The checkpoint the node started from is durable, and nothing after it: resume re-runs
        # the node from there (ADR 0002, F3).
        assert death.steps == list(range(-1, step))
        assert node not in death.writes[step - 1]


@pytest.mark.parametrize("durability", ["async", "sync"])
@pytest.mark.parametrize(("occurrence", "node"), [(1, "charge"), (2, "notify")])
def test_t5_dies_after_the_nodes_writes_are_saved_before_its_checkpoint(
    durability: str, occurrence: int, node: str
) -> None:
    death = crash_run(durability, "T5", occurrence)
    assert (death.point, death.node, death.occurrence) == ("T5", node, occurrence)
    assert death.effects == list(w1.EXPECTED_EFFECTS)[:occurrence]
    step = w1.PLAN_STEP + occurrence
    assert death.steps == list(range(-1, step))
    assert node in death.writes[step - 1]


@pytest.mark.parametrize("durability", ["async", "sync"])
@pytest.mark.parametrize(("occurrence", "node"), [(1, "charge"), (2, "notify")])
def test_t6_dies_after_the_super_step_checkpoint(
    durability: str, occurrence: int, node: str
) -> None:
    death = crash_run(durability, "T6", occurrence)
    assert (death.point, death.node, death.occurrence) == ("T6", node, occurrence)
    assert death.effects == list(w1.EXPECTED_EFFECTS)[:occurrence]
    assert death.steps == list(range(-1, w1.PLAN_STEP + occurrence + 1))


@pytest.mark.parametrize("fault", ["T5", "T6"])
@pytest.mark.parametrize(("occurrence", "node"), [(1, "charge"), (2, "notify")])
def test_t5_and_t6_under_exit_die_after_the_node_returned_with_nothing_saved(
    fault: str, occurrence: int, node: str
) -> None:
    # Plan Section 4.5: under `exit` they fire at the same code points, nothing persisted yet.
    death = crash_run("exit", fault, occurrence)
    assert (death.point, death.node, death.occurrence) == (fault, node, occurrence)
    assert death.effects == list(w1.EXPECTED_EFFECTS)[:occurrence]
    assert death.steps == []


@pytest.mark.parametrize("fault", ["T2", "T4"])
def test_under_async_the_node_dies_only_once_its_start_checkpoint_is_saved(fault: str) -> None:
    # Every checkpoint save lags past the crash point: without the wait the worker would die
    # before the step 1 checkpoint is durable, and resume would re-run `plan` too.
    death = crash_run("async", fault, saver=SlowCheckpointSaver())
    assert death.steps == [-1, 0, 1]


def test_under_async_t5_waits_for_the_nodes_writes_when_they_lag() -> None:
    death = crash_run("async", "T5", saver=SlowWritesSaver())
    assert death.steps == [-1, 0, 1]
    assert "charge" in death.writes[1]


@pytest.mark.parametrize("fault", ["T5", "T6"])
def test_under_async_nothing_runs_while_a_background_save_is_dying(fault: str) -> None:
    # T5 and T6 die in a background save; the SIGKILL takes a moment to land. Meanwhile the
    # loop must not go on to `notify`: a slow death shows any effect it would let through.
    config = RunConfig(run_id=f"u-slow-death-{fault}", durability="async", fault=fault)
    recorder = Recorder()
    seen: list[list[str]] = []

    def die(point: str, node: str, count: int) -> None:
        if not seen:
            with recorder.lock:
                seen.append(list(recorder.effects))
            time.sleep(DELAY_S)
            with recorder.lock:
                seen.append(list(recorder.effects))
        raise Died

    with pytest.raises(Died):
        run(
            config,
            0,
            MemoryCrashSaver(),
            w1.Tools(charge=recorder.charge, notify=recorder.notify),
            die=die,
        )
    assert seen == [[w1.CHARGE_EFFECT], [w1.CHARGE_EFFECT]]


@pytest.mark.parametrize("durability", DURABILITIES)
def test_without_a_fault_w1_completes_with_its_expected_effects(durability: str) -> None:
    config = RunConfig(run_id=f"u-{durability}-none", durability=durability, fault="none")
    recorder = Recorder()
    final = run(
        config, 0, MemoryCrashSaver(), w1.Tools(charge=recorder.charge, notify=recorder.notify)
    )
    assert final["done"] is True
    assert recorder.effects == list(w1.EXPECTED_EFFECTS)
