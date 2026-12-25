"""The worker's re-submission rule, state by state (ticket 4.3, AC12; ADR 0007, Section 3).

A restarted worker calls the graph with `None` when the thread holds a checkpoint and with the
run's input when it holds none, whatever the durability: the test is `saver.get_tuple(thread)
is None`. Each test here builds one state of ADR 0007's table with the in-memory checkpointer,
runs attempt 1 as the worker does (`worker.run_attempt`), and reads what the attempt did: the
mode it reports, whether the model was asked for `plan` again, and which tool calls ran, at
which step and with which logical-step key.

A unit test cannot kill its own process, so a SIGKILL is modelled as ADR 0007's probe did: by a
checkpointer that drops every save from the moment of the kill. The thread then holds what was
saved before, which under `exit` is nothing (ADR 0002, F4, observed on Postgres). The real
SIGKILL and the real error exit run in `tests/integration/test_crashpoints.py`.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_config

from eoa.effects.key import key_from_config, logical_step_key
from eoa.model.scripted import NODE_KEY, STEP_KEY, ScriptedChatModel
from eoa.runtime import worker
from eoa.runtime.crashpoints import CrashPointSaver
from eoa.services.contract import RunConfig
from eoa.workloads import w1

DURABILITIES = ("exit", "async", "sync")
SAVING = ("async", "sync")  # the durabilities that save a checkpoint during the run
# The model's decisions, each as (node, step): reset before every test.
ASKED: list[tuple[str, int]] = []
PLAN = ("plan", w1.PLAN_STEP)
CHARGE_STEP = w1.PLAN_STEP + 1
NOTIFY_STEP = w1.PLAN_STEP + 2


class Died(BaseException):
    """The modelled SIGKILL: unwinds the run as no `except Exception` can catch."""


class BoomError(Exception):
    """An ordinary error of a tool call: the worker would exit with status 1."""


class CountingModel(ScriptedChatModel):
    """The scripted model, which notes each decision it is asked for."""

    def _generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any):
        metadata = run_manager.metadata if run_manager is not None else {}
        ASKED.append((metadata.get(NODE_KEY), metadata.get(STEP_KEY)))
        return super()._generate(messages, stop, run_manager, **kwargs)


class KillableSaver(CrashPointSaver, InMemorySaver):
    """The in-memory checkpointer; once `killed`, every save is dropped, as after a SIGKILL."""

    killed = False

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        if self.killed:
            # What a save returns, without the save: the config of the checkpoint.
            held = {**config["configurable"], "checkpoint_id": checkpoint["id"]}
            return {**config, "configurable": held}
        return super().put(config, checkpoint, metadata, new_versions)

    def put_writes(
        self, config: RunnableConfig, writes: Any, task_id: str, task_path: str = ""
    ) -> None:
        if not self.killed:
            super().put_writes(config, writes, task_id, task_path)

    def kill(self, *crossing: object) -> None:
        """The `die` of a crash point: nothing is saved from here on, and the run unwinds."""
        self.killed = True
        raise Died

    def restart(self) -> None:
        """A new worker's saves reach the checkpointer again."""
        self.killed = False

    def steps(self, run_id: str) -> list[int]:
        saved = self.list({"configurable": {"thread_id": run_id}})
        return sorted(item.metadata["step"] for item in saved)


class Tools:
    """W1's tools: each call notes its node, its step and its logical-step key (index 0).

    `fail` lists what the next calls of `charge` do before they are noted as effects: `"boom"`
    raises an ordinary error, `"die"` kills the worker (`saver.kill`).
    """

    def __init__(self, saver: KillableSaver, fail: tuple[str, ...] = ()) -> None:
        self.saver = saver
        self.fail = list(fail)
        self.calls: list[tuple[str, int, str]] = []
        self.effects: list[str] = []

    def _note(self) -> None:
        config = get_config()
        metadata = config["metadata"]
        self.calls.append(
            (metadata["langgraph_node"], metadata["langgraph_step"], key_from_config(config, 0))
        )

    def charge(self, run_id: str, amount_cents: int) -> int:
        self._note()
        if self.fail:
            how = self.fail.pop(0)
            if how == "die":
                self.saver.kill()
            raise BoomError("the charge call failed")
        self.effects.append(w1.CHARGE_EFFECT)
        return len(self.effects)

    def notify(self, run_id: str, to: str, subject: str, body: str) -> int:
        self._note()
        self.effects.append(w1.EMAIL_EFFECT)
        return len(self.effects)

    def bound(self) -> w1.Tools:
        return w1.Tools(charge=self.charge, notify=self.notify)


@pytest.fixture(autouse=True)
def counting_model(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """`worker.run_attempt` builds its model itself: give it the one that counts."""
    ASKED.clear()
    monkeypatch.setattr(worker, "ScriptedChatModel", CountingModel)
    yield
    ASKED.clear()


def run_config(durability: str, name: str, fault: str = "none") -> RunConfig:
    return RunConfig(run_id=f"rule-{name}-{durability}", durability=durability, fault=fault)


def key_of(config: RunConfig, node: str, step: int) -> str:
    return logical_step_key(config.run_id, step, node, ("__pregel_pull", node), 0)


def whole_run(config: RunConfig) -> list[tuple[str, int, str]]:
    """The tool calls of a run from its input: `charge`, then `notify`, each at its step."""
    return [
        ("charge", CHARGE_STEP, key_of(config, "charge", CHARGE_STEP)),
        ("notify", NOTIFY_STEP, key_of(config, "notify", NOTIFY_STEP)),
    ]


def restart(
    config: RunConfig, saver: KillableSaver, attempt: int = 1
) -> tuple[worker.Attempt, Tools]:
    """Attempt `attempt` of `config`, as a new worker: new tools, and saves that land."""
    saver.restart()
    ASKED.clear()
    tools = Tools(saver)
    return worker.run_attempt(config, attempt, saver, tools.bound()), tools


# --- the rule itself --------------------------------------------------------------------------


def test_the_mode_of_an_attempt_is_decided_by_the_thread_and_not_by_the_durability() -> None:
    assert [worker.resume_mode(0, held) for held in (False, True)] == ["start", "start"]
    for attempt in (1, 2, 3):
        assert worker.resume_mode(attempt, False) == "resubmit"
        assert worker.resume_mode(attempt, True) == "invoke_none"
    with pytest.raises(ValueError, match="-1"):
        worker.resume_mode(-1, False)


@pytest.mark.parametrize("durability", DURABILITIES)
def test_the_input_of_each_mode_is_the_runs_input_or_none(durability: str) -> None:
    config = run_config(durability, "input")
    submitted = {"run_id": config.run_id, "amount_cents": 1250, "email": "customer@example.test"}
    assert worker.resume_input(config, "start") == submitted
    assert worker.resume_input(config, "resubmit") == submitted
    assert worker.resume_input(config, "invoke_none") is None
    with pytest.raises(ValueError, match="later"):
        worker.resume_input(config, "later")


@pytest.mark.parametrize("durability", DURABILITIES)
def test_attempt_0_submits_the_input_whatever_the_thread_holds(durability: str) -> None:
    config = run_config(durability, "first")
    saver = KillableSaver()
    tools = Tools(saver)
    assert not worker.holds_checkpoint(saver, config.run_id)
    first = worker.run_attempt(config, 0, saver, tools.bound())
    assert (first.resume, first.state["done"]) == ("start", True)
    assert tools.calls == whole_run(config) and ASKED == [PLAN]
    assert worker.holds_checkpoint(saver, config.run_id)


# --- the states of ADR 0007's table -----------------------------------------------------------


@pytest.mark.parametrize("durability", DURABILITIES)
def test_ac12_a_thread_never_run_gets_the_input(durability: str) -> None:
    config = run_config(durability, "fresh")
    saver = KillableSaver()
    assert saver.get_tuple({"configurable": {"thread_id": config.run_id}}) is None
    attempt, tools = restart(config, saver)
    assert (attempt.resume, attempt.state["done"]) == ("resubmit", True)
    assert tools.calls == whole_run(config) and ASKED == [PLAN]


def test_ac12_under_exit_a_kill_saves_nothing_and_the_input_is_submitted_again() -> None:
    config = run_config("exit", "kill", fault="T4")
    saver = KillableSaver()
    first = Tools(saver)
    with pytest.raises(Died):
        worker.run_attempt(config, 0, saver, first.bound(), die=saver.kill)
    assert first.effects == [w1.CHARGE_EFFECT]
    assert saver.steps(config.run_id) == []
    attempt, tools = restart(config, saver)
    assert (attempt.resume, attempt.state["done"]) == ("resubmit", True)
    # The graph runs again from `plan`, and each step has the key of its first execution.
    assert ASKED == [PLAN]
    assert tools.calls == whole_run(config)
    assert tools.calls[0] == first.calls[0]


@pytest.mark.parametrize("durability", DURABILITIES)
def test_ac12_after_an_error_exit_the_failed_node_is_executed_again_alone_at_its_step(
    durability: str,
) -> None:
    config = run_config(durability, "error")
    saver = KillableSaver()
    first = Tools(saver, fail=("boom",))
    with pytest.raises(BoomError):
        worker.run_attempt(config, 0, saver, first.bound())
    assert first.calls == whole_run(config)[:1] and first.effects == []
    # The run that ended by an error left a checkpoint, under `exit` too: the exit-time save.
    assert saver.steps(config.run_id) == ([1] if durability == "exit" else [-1, 0, 1])
    attempt, tools = restart(config, saver)
    assert (attempt.resume, attempt.state["done"]) == ("invoke_none", True)
    # The model is not asked for `plan` again; `charge` runs again at its step, with its key.
    assert ASKED == []
    assert tools.calls == whole_run(config)
    assert tools.effects == [w1.CHARGE_EFFECT, w1.EMAIL_EFFECT]


@pytest.mark.parametrize("durability", DURABILITIES)
def test_ac12_two_error_exits_in_a_row_resume_the_same_step_twice(durability: str) -> None:
    config = run_config(durability, "errors")
    saver = KillableSaver()
    first = Tools(saver, fail=("boom",))
    with pytest.raises(BoomError):
        worker.run_attempt(config, 0, saver, first.bound())
    saver.restart()
    ASKED.clear()
    second = Tools(saver, fail=("boom",))
    with pytest.raises(BoomError):
        worker.run_attempt(config, 1, saver, second.bound())
    assert second.calls == first.calls == whole_run(config)[:1]
    attempt, tools = restart(config, saver, attempt=2)
    assert (attempt.resume, attempt.state["done"]) == ("invoke_none", True)
    assert ASKED == [] and tools.calls == whole_run(config)


@pytest.mark.parametrize("durability", DURABILITIES)
def test_ac12_a_finished_thread_is_not_run_again(durability: str) -> None:
    config = run_config(durability, "finished")
    saver = KillableSaver()
    worker.run_attempt(config, 0, saver, Tools(saver).bound())
    attempt, tools = restart(config, saver)
    assert (attempt.resume, attempt.state["done"]) == ("invoke_none", True)
    assert tools.calls == [] and ASKED == []


@pytest.mark.parametrize("durability", SAVING)
def test_ac12_a_kill_before_any_checkpoint_leaves_an_empty_thread_which_gets_the_input(
    durability: str,
) -> None:
    config = run_config(durability, "kill-early")
    saver = KillableSaver()
    saver.killed = True  # the kill came before any save ended
    first = Tools(saver, fail=("die",))
    with pytest.raises(Died):
        worker.run_attempt(config, 0, saver, first.bound())
    assert saver.steps(config.run_id) == []
    # `None` would raise `EmptyInputError` here; the rule gives the input.
    attempt, tools = restart(config, saver)
    assert (attempt.resume, attempt.state["done"]) == ("resubmit", True)
    assert ASKED == [PLAN] and tools.calls == whole_run(config)
    assert tools.calls[0] == first.calls[0]


@pytest.mark.parametrize("durability", SAVING)
def test_ac12_a_kill_after_a_checkpoint_is_resumed_with_none(durability: str) -> None:
    config = run_config(durability, "kill-late", fault="T4")
    saver = KillableSaver()
    first = Tools(saver)
    with pytest.raises(Died):
        worker.run_attempt(config, 0, saver, first.bound(), die=saver.kill)
    assert saver.steps(config.run_id) == [-1, 0, 1]
    attempt, tools = restart(config, saver)
    assert (attempt.resume, attempt.state["done"]) == ("invoke_none", True)
    assert ASKED == [] and tools.calls == whole_run(config)
    # Without a fix the resumed `charge` is a second effect, as in v0.1.0.
    assert first.effects + tools.effects == [w1.CHARGE_EFFECT, w1.CHARGE_EFFECT, w1.EMAIL_EFFECT]


def test_run_returns_the_final_state_of_the_attempt() -> None:
    config = run_config("sync", "state")
    saver = KillableSaver()
    final = worker.run(config, 0, saver, Tools(saver).bound())
    assert final["done"] is True and final["run_id"] == config.run_id


def test_ac13_the_docstring_of_the_worker_says_what_it_does_under_exit() -> None:
    text = " ".join((worker.__doc__ or "").split())
    assert "starts over on the same thread" not in text
    assert "whatever the durability" in text
    assert "`saver.get_tuple(thread) is None`" in text
