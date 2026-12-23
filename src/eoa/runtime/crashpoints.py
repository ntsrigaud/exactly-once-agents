"""The worker crash points T2, T4, T5 and T6 (plan Section 4.3, ADR 0005 Section 3).

A run selects one fault and an occurrence (`RunConfig.fault`, `RunConfig.occurrence`). When the
worker crosses that point for the occurrence-th time, it dies there: `crash` reports the point on
stdout, then sends SIGKILL to its own process, the same crash as an external `kill -9`, with no
signalling race (plan Section 4.2). Only the first worker of a run is armed: a restarted worker
resumes past the point without dying again, so a run crashes at most once.

The points sit in W1's tool nodes, `charge` (occurrence 1) and `notify` (occurrence 2):

- T2 and T4: W1 calls its `crashpoint(point, node)` hook, `Placement.node_hook`, before the tool
  call and after its reply, before the node returns.
- T5: the node's writes are saved, its super-step checkpoint is not. Under `async` and `sync` the
  checkpointer's hooks (`CrashPointSaver`) place it in the save of that checkpoint, once the
  node's writes are in the checkpointer and before the checkpoint is written.
- T6: the super-step checkpoint after the node is saved: right after that save returns.
- Under `exit` nothing is saved during the run (ADR 0002, F4), so T5 and T6 fire at the same code
  points with nothing persisted (plan Section 4.5): when the run's stream reports the node's
  result (T5) and the checkpoint of its super-step (T6), before the next node starts.

Under `async` a node can start before the checkpoint it starts from is saved (ADR 0002, N1). A
crash there would resume from an earlier checkpoint, or find none, so the run's path would hang
on a race. The crossing that kills therefore waits, bounded by `SAVE_WAIT_S`, until that
checkpoint is saved (T2, T4), or until the node's writes are (T5), and only then dies: every run
of a cell takes the same path (plan Section 4.1, rule 4). The wait delays the crash only; the
node has still not returned, and its checkpoint is still unsaved. For the same reason, under
`async` the next node would start while a tool node's checkpoint is still being saved in the
background: when the worker dies at T5 or T6, the run's stream holds the loop at that checkpoint
until its save has passed both crossings. When the save died at one of them instead, the loop's
thread dies there too, as the save thread's SIGKILL may not have landed yet: nothing after the
node runs before the crash.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
)
from langgraph.config import get_config

from eoa.services.contract import DURABILITIES, FAULTS, WORKER_CRASH_POINTS

# W1's tool nodes, in the order a run crosses them: the nodes W1 calls its crash-point hook in.
TOOL_NODES = ("charge", "notify")
# The longest a killing crossing waits for the save it needs before it fails the run instead.
SAVE_WAIT_S = 10.0
# The path of a node's task in a super-step: ("__pregel_pull", <node>) (ADR 0002, N0).
PULL = "__pregel_pull"

Die = Callable[[str, str, int], None]

# Taken by the first thread that dies and never released: the crash is reported once.
_DYING = threading.Lock()


def crash(point: str, node: str, occurrence: int) -> None:
    """Die here: report the crossing on stdout as one JSON line, then SIGKILL this process.

    A second thread that dies while the first one's SIGKILL lands (`CrashPoints.die_again`)
    blocks here until it lands, so the supervisor reads one whole report.
    """
    _DYING.acquire()
    print(json.dumps({"crashpoint": point, "node": node, "occurrence": occurrence}), flush=True)
    sys.stderr.flush()
    os.kill(os.getpid(), signal.SIGKILL)


class CrashPoints:
    """The run's worker crash point: which crossing of which point dies, in this worker."""

    def __init__(
        self, fault: str, occurrence: int = 1, *, armed: bool = True, die: Die = crash
    ) -> None:
        if fault not in FAULTS:
            raise ValueError(f"fault {fault!r} is not one of {FAULTS}")
        if occurrence < 1:
            raise ValueError(f"occurrence {occurrence!r} must be at least 1")
        self.fault = fault
        self.occurrence = occurrence
        self.armed = armed
        self._die = die
        self._lock = threading.Lock()
        self.crossings: Counter[str] = Counter()
        self.fired: tuple[str, str, int] | None = None

    def dies_at(self, points: Sequence[str]) -> bool:
        """Whether this worker is to die, or has died, at one of `points`."""
        return self.armed and self.fault in points

    def die_again(self) -> None:
        """Die where this worker already died, from another thread that must not go on."""
        with self._lock:
            fired = self.fired
        if fired is not None:
            self._die(*fired)

    def fires_next(self, point: str) -> bool:
        """Whether the next crossing of `point` is the one that dies."""
        with self._lock:
            return (
                self.armed
                and self.fired is None
                and point == self.fault
                and self.crossings[point] + 1 == self.occurrence
            )

    def cross(self, point: str, node: str) -> None:
        """Count a crossing of `point` in `node`; die when it is the run's selected one."""
        if point not in WORKER_CRASH_POINTS:
            raise ValueError(f"{point} is not a worker crash point {WORKER_CRASH_POINTS}")
        with self._lock:
            self.crossings[point] += 1
            count = self.crossings[point]
            dies = (
                self.armed
                and self.fired is None
                and point == self.fault
                and count == self.occurrence
            )
            if dies:
                self.fired = (point, node, count)
        if dies:
            self._die(point, node, count)


def node_of(task_path: str) -> str | None:
    """The node of a pull task's path as a saver receives it (`~__pregel_pull, charge`)."""
    parts = task_path.removeprefix("~").split(", ")
    return parts[1] if len(parts) == 2 and parts[0] == PULL else None


class Placement:
    """Where the crash points sit in one worker's run of W1 (see the module docstring)."""

    def __init__(self, points: CrashPoints, durability: str, wait_s: float = SAVE_WAIT_S) -> None:
        if durability not in DURABILITIES:
            raise ValueError(f"durability {durability!r} is not one of {DURABILITIES}")
        self.points = points
        self.durability = durability
        self.wait_s = wait_s
        self._cond = threading.Condition()
        self._steps: dict[int, str] = {}  # super-step -> the tool node that runs in it
        self._saved: set[str] = set()  # checkpoint ids this process saved
        self._closed: set[str] = set()  # those saved and past their T6 crossing
        self._written: set[tuple[str, str]] = set()  # (start checkpoint id, node) writes saved

    def _cross(self, point: str, node: str) -> None:
        try:
            self.points.cross(point, node)
        finally:
            with self._cond:
                self._cond.notify_all()

    def _wait(self, ready: Callable[[], bool], what: str) -> None:
        with self._cond:
            if not self._cond.wait_for(ready, timeout=self.wait_s):
                raise RuntimeError(
                    f"{what} was not saved within {self.wait_s} s;"
                    " the crash cannot fire at its point"
                )

    def _tool_node(self, metadata: Mapping[str, Any] | None) -> str | None:
        """The tool node whose super-step a loop checkpoint closes, if any."""
        if not metadata or metadata.get("source") != "loop":
            return None
        step = metadata.get("step")
        with self._cond:
            return self._steps.get(step) if isinstance(step, int) else None

    # --- T2 and T4: W1's hook, inside the tool node ---------------------------------------

    def node_hook(self, point: str, node: str) -> None:
        """W1's `crashpoint(point, node)`: T2 before the tool call, T4 after its reply."""
        config = get_config()
        step = config.get("metadata", {}).get("langgraph_step")
        start = config.get("configurable", {}).get("checkpoint_map", {}).get("")
        if isinstance(step, int):
            with self._cond:
                self._steps[step] = node
        if self.durability != "exit" and self.points.fires_next(point):
            self._wait(lambda: start in self._saved, f"the checkpoint {node} starts from")
        self._cross(point, node)

    # --- T5 and T6 under `async` and `sync`: the checkpointer's saves ---------------------

    def saved_writes(self, config: RunnableConfig, task_path: str) -> None:
        node = node_of(task_path)
        start = config.get("configurable", {}).get("checkpoint_id")
        if node is None or not isinstance(start, str):
            return
        with self._cond:
            self._written.add((start, node))
            self._cond.notify_all()

    def saving_checkpoint(self, config: RunnableConfig, metadata: CheckpointMetadata) -> str | None:
        """Before a checkpoint is saved: T5 when it closes a tool node's super-step."""
        node = self._tool_node(metadata)
        if node is None or self.durability == "exit":
            return None
        start = config.get("configurable", {}).get("checkpoint_id")
        if self.points.fires_next("T5"):
            self._wait(lambda: (start, node) in self._written, f"the writes of {node}")
        self._cross("T5", node)
        return node

    def saved_checkpoint(self, checkpoint_id: str, node: str | None) -> None:
        """After a checkpoint is saved: T6 when it closes a tool node's super-step."""
        with self._cond:
            self._saved.add(checkpoint_id)
            self._cond.notify_all()
        if node is not None:
            self._cross("T6", node)
        with self._cond:
            self._closed.add(checkpoint_id)
            self._cond.notify_all()

    # --- The run's stream: between two super-steps, in the loop's thread ------------------

    def observe(self, mode: str, payload: Any) -> None:
        """One item of the run's stream (`tasks` and `checkpoints` modes).

        Under `exit` it places T5 and T6. Under `async` the next node would start while the
        super-step checkpoint is still being saved, so when this worker dies at T5 or T6 the
        stream holds the loop at each tool node's checkpoint until its save has passed both
        crossings; when the save died there instead, the loop's thread dies too, as the SIGKILL
        may not have landed yet: nothing after the node runs before the crash.
        """
        if not isinstance(payload, Mapping):
            return
        if self.durability != "exit":
            if mode == "checkpoints" and self.points.dies_at(("T5", "T6")):
                node = self._tool_node(payload.get("metadata"))
                checkpoint_id = (
                    payload.get("config", {}).get("configurable", {}).get("checkpoint_id")
                )
                if node is not None:
                    self._wait(
                        lambda: checkpoint_id in self._closed or self.points.fired is not None,
                        f"the checkpoint after {node}",
                    )
                    if checkpoint_id not in self._closed:
                        # The save died at T5 or T6; its SIGKILL may not have landed yet.
                        self.points.die_again()
            return
        if mode == "tasks" and "result" in payload and payload.get("error") is None:
            node = payload.get("name")
            if node in TOOL_NODES:
                self._cross("T5", str(node))
        elif mode == "checkpoints":
            node = self._tool_node(payload.get("metadata"))
            if node is not None:
                self._cross("T6", node)


class CrashPointSaver(BaseCheckpointSaver[str]):
    """A checkpointer mixin that tells the run's `Placement` about each save.

    Put it before a concrete saver, `class S(CrashPointSaver, PostgresSaver)`, and set
    `placement` before the run; without one it only saves.
    """

    placement: Placement | None = None

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        placement = self.placement
        if placement is None:
            return super().put(config, checkpoint, metadata, new_versions)
        node = placement.saving_checkpoint(config, metadata)
        saved = super().put(config, checkpoint, metadata, new_versions)
        placement.saved_checkpoint(checkpoint["id"], node)
        return saved

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        super().put_writes(config, writes, task_id, task_path)
        if self.placement is not None:
            self.placement.saved_writes(config, task_path)
