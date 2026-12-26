"""The run's input in the worker, the supervisor and the agent host (ticket 5.2, #166).

ADR 0005, amended 2026-12-26: a `RunConfig` may carry `amount_cents` and `recipient`. The
worker then builds W1's script and the thread's input from them, and from its two constants
for a run without one; every attempt of a run is given the same `RunConfig`; the `run_start`
event never carries the input; and the model in the worker is the scripted one in both cases.

- AC2: the charge and the email carry the input under each fix value, and the constants of
  today without one.
- AC3 and AC5 (ADR 0012, Validation, #166): after a crash at T4 under each durability, every
  attempt sends the same arguments under the same keys, no call is refused for its arguments,
  and every chat model invoked is `ScriptedChatModel`, counted.

W1 runs on an in-memory checkpointer, as in `test_resubmission_rule.py`: a SIGKILL is a
checkpointer that drops every save from the moment of the kill. The services are stand-ins
that keep what each call would put on the wire and refuse a key met again with other
arguments, as a service with `dedup` on does (422 `key_reused`). The real worker, services and
Postgres run in `tests/integration/test_effects.py`.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import types
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.memory import InMemorySaver

from eoa.effects import IntentMismatch, MemoryIntentStore
from eoa.model.scripted import ScriptedChatModel
from eoa.runtime import agent_host, supervisor, worker
from eoa.runtime.crashpoints import CrashPointSaver
from eoa.services.contract import DURABILITIES, FIXES, TOOLS, RunConfig
from eoa.services.ledger import Effect, MemoryLedger

AMOUNT = 4321
RECIPIENT = "ada.lovelace+receipt@example.org"
SEVEN = ["run_id", "workload", "durability", "fault", "occurrence", "fix", "seed"]
Env = Callable[[str], dict[str, str]]
# The class of every chat model invoked, in order: reset before every test.
invoked: list[type] = []


def charge_args(amount_cents: int) -> dict[str, Any]:
    return {"amount_cents": amount_cents}


def email_args(amount_cents: int, recipient: str) -> dict[str, Any]:
    return {
        "to": recipient,
        "subject": "Payment received",
        "body": f"We charged {amount_cents} cents to your card.",
    }


class Died(BaseException):
    """The modelled SIGKILL: unwinds the run as no `except Exception` can catch."""


class KeyReusedError(Exception):
    """The stand-in's refusal of a key it knows with other arguments."""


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
            held = {**config["configurable"], "checkpoint_id": checkpoint["id"]}
            return {**config, "configurable": held}
        return super().put(config, checkpoint, metadata, new_versions)

    def put_writes(
        self, config: RunnableConfig, writes: Any, task_id: str, task_path: str = ""
    ) -> None:
        if not self.killed:
            super().put_writes(config, writes, task_id, task_path)

    def kill(self, *crossing: object) -> None:
        self.killed = True
        raise Died


class Client:
    """A `ServiceClient` stand-in: it keeps the arguments and the key of each call.

    A key it knows with other arguments is refused and noted in `refused`: what a service
    with `dedup` on answers with 422 `key_reused` (ADR 0007, Section 4).
    """

    def __init__(self, service: str) -> None:
        self.ledger = MemoryLedger(TOOLS[service])
        self.sent: list[tuple[dict[str, Any], str | None]] = []
        self.refused: list[str] = []
        self._first: dict[str, dict[str, Any]] = {}

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def call(self, run_id: str, args: Mapping[str, Any], key: str | None = None) -> Effect:
        sent = dict(args)
        if key is not None and self._first.setdefault(key, sent) != sent:
            self.refused.append(key)
            raise KeyReusedError(key)
        self.sent.append((sent, key))
        return self.ledger.record(run_id, args, key)

    def read_back(self, run_id: str, key: str) -> list[Effect]:
        return self.ledger.effects(run_id, key)

    def args(self) -> list[dict[str, Any]]:
        """The arguments of every call that was sent, in order."""
        return [args for args, _key in self.sent]

    def keys(self) -> set[str | None]:
        return {key for _args, key in self.sent}


class Stack:
    """What outlives a worker: the two services, the intent log and the checkpointer."""

    def __init__(self) -> None:
        self.payments = Client("payments")
        self.email = Client("email")
        self.intents = MemoryIntentStore()
        self.saver = KillableSaver()

    def attempt(self, config: RunConfig, attempt: int) -> worker.Attempt:
        """Attempt `attempt` of `config` as a new worker: its saves land, its tools are new."""
        self.saver.killed = False
        tools = worker.bind_tools(config, self.payments, self.email, self.intents)
        return worker.run_attempt(config, attempt, self.saver, tools, die=self.saver.kill)


@pytest.fixture(autouse=True)
def invoked_models(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Note the class of every chat model that is invoked, whatever built it."""
    invoked.clear()
    invoke = BaseChatModel.invoke

    def noting(self: BaseChatModel, *args: Any, **kwargs: Any) -> Any:
        invoked.append(type(self))
        return invoke(self, *args, **kwargs)

    monkeypatch.setattr(BaseChatModel, "invoke", noting)
    yield
    invoked.clear()


def run_config(name: str, fix: str = "none", durability: str = "sync", **more: Any) -> RunConfig:
    run_id = f"in-{name}-{fix}-{durability}"
    return RunConfig(run_id=run_id, durability=durability, fix=fix, **more)


def with_input(name: str, fix: str = "none", durability: str = "sync", **more: Any) -> RunConfig:
    return run_config(name, fix, durability, amount_cents=AMOUNT, recipient=RECIPIENT, **more)


# --- AC2: what the worker gives the graph and the script --------------------------------------


@pytest.mark.parametrize("fix", FIXES)
def test_ac2_with_an_input_the_charge_and_the_email_carry_it_under_each_fix(fix: str) -> None:
    config = with_input("given", fix, fault="none")
    stack = Stack()
    done = stack.attempt(config, 0)
    assert (done.resume, done.state["done"]) == ("start", True)
    assert stack.payments.args() == [charge_args(AMOUNT)]
    assert stack.email.args() == [email_args(AMOUNT, RECIPIENT)]
    # The thread's input holds the same two values.
    assert (done.state["amount_cents"], done.state["email"]) == (AMOUNT, RECIPIENT)
    assert worker.graph_input(config) == {
        "run_id": config.run_id,
        "amount_cents": AMOUNT,
        "email": RECIPIENT,
    }
    assert invoked == [ScriptedChatModel]


@pytest.mark.parametrize("fix", FIXES)
def test_ac2_without_an_input_they_carry_the_constants_of_today(fix: str) -> None:
    assert (worker.AMOUNT_CENTS, worker.EMAIL) == (1250, "customer@example.test")
    config = run_config("absent", fix, fault="none")
    assert (config.amount_cents, config.recipient) == (None, None)
    stack = Stack()
    done = stack.attempt(config, 0)
    assert done.state["done"] is True
    assert stack.payments.args() == [charge_args(1250)]
    assert stack.email.args() == [email_args(1250, "customer@example.test")]
    assert (done.state["amount_cents"], done.state["email"]) == (1250, "customer@example.test")
    assert worker.graph_input(config) == {
        "run_id": config.run_id,
        "amount_cents": 1250,
        "email": "customer@example.test",
    }
    assert invoked == [ScriptedChatModel]


def test_ac2_the_run_input_of_a_config_is_its_own_or_the_two_constants() -> None:
    assert worker.run_input(with_input("pair", fault="none")) == (AMOUNT, RECIPIENT)
    constants = (worker.AMOUNT_CENTS, worker.EMAIL)
    assert worker.run_input(run_config("pair", fault="none")) == constants


def test_a_config_with_both_fields_null_runs_with_the_constants_and_emits_seven_names(
    tmp_path: Path,
) -> None:
    """#169, AC9: from the JSON of a run whose input is null twice, to what it charges and to
    the `run_start` event."""
    plain = run_config("null", "both", fault="none")
    config = RunConfig.from_json({**plain.to_json(), "amount_cents": None, "recipient": None})
    stack = Stack()
    assert stack.attempt(config, 0).state["done"] is True
    assert stack.payments.args() == [charge_args(worker.AMOUNT_CENTS)]
    assert stack.email.args() == [email_args(worker.AMOUNT_CENTS, worker.EMAIL)]
    path = tmp_path / "events.jsonl"
    supervisor.supervise(
        config,
        supervisor.Events(path, config.run_id),
        tmp_path / "workers",
        dict(os.environ),
        argv=lambda run, attempt: [sys.executable, "-c", "raise SystemExit(0)"],
        holds_checkpoint=lambda run_id: True,
    )
    start = supervisor.read_events(path)[0]
    assert start["event"] == "run_start"
    assert list(start) == ["ts", "run_id", "event", *SEVEN[1:]]


# --- AC3 and AC5: every attempt at T4, under each durability ----------------------------------


@pytest.mark.parametrize("fix", FIXES)
@pytest.mark.parametrize("durability", DURABILITIES)
def test_ac3_every_attempt_at_t4_sends_the_same_arguments_and_only_the_scripted_model_is_called(
    durability: str, fix: str
) -> None:
    config = with_input("t4", fix, durability, fault="T4")
    stack = Stack()
    with pytest.raises(Died):
        stack.attempt(config, 0)
    # Attempt 0 died once its charge was answered, before any email.
    assert (stack.payments.args(), stack.email.args()) == ([charge_args(AMOUNT)], [])
    # Under `exit` the kill saved nothing and the input is submitted again; otherwise the
    # thread resumes from its checkpoint (ADR 0007, Section 3).
    resume = "resubmit" if durability == "exit" else "invoke_none"
    done = stack.attempt(config, 1)
    assert (done.resume, done.state["done"]) == (resume, True)
    assert (done.state["amount_cents"], done.state["email"]) == (AMOUNT, RECIPIENT)
    # Every call of every attempt carries the run's input, under one key per logical step.
    # Without the intent log the resumed `charge` is sent again, with the same arguments.
    charges = 1 if fix in ("client", "both") else 2
    assert stack.payments.args() == [charge_args(AMOUNT)] * charges
    assert stack.email.args() == [email_args(AMOUNT, RECIPIENT)]
    assert len(stack.payments.keys()) == len(stack.email.keys()) == 1
    # No call was refused for its arguments, by a service or by the decorator (the attempt
    # ended without `IntentMismatch`).
    assert (stack.payments.refused, stack.email.refused) == ([], [])
    # The model is asked once per execution of `plan`, and it is the scripted one each time.
    assert invoked == [ScriptedChatModel] * (2 if durability == "exit" else 1)


@pytest.mark.parametrize("fix", ["client", "both"])
def test_ac3_an_attempt_given_another_amount_would_be_refused_for_its_arguments(fix: str) -> None:
    """What the same `RunConfig` in every attempt prevents: the control of the test above."""
    config = with_input("other", fix, "exit", fault="T4")
    stack = Stack()
    with pytest.raises(Died):
        stack.attempt(config, 0)
    other = dataclasses.replace(config, amount_cents=AMOUNT + 1)
    with pytest.raises(IntentMismatch, match="args_hash"):
        stack.attempt(other, 1)
    assert stack.payments.args() == [charge_args(AMOUNT)]


def test_ac3_a_service_refuses_a_key_met_again_with_other_arguments() -> None:
    config = with_input("reused", "server", "exit", fault="T4")
    stack = Stack()
    with pytest.raises(Died):
        stack.attempt(config, 0)
    with pytest.raises(KeyReusedError):
        stack.attempt(dataclasses.replace(config, amount_cents=AMOUNT + 1), 1)
    assert len(stack.payments.refused) == 1


# --- the supervisor and the agent host: where the input is written ----------------------------


def test_ac3_the_supervisor_gives_every_attempt_the_same_run_config(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    config = with_input("same", "both", fault="T4")
    given: list[tuple[RunConfig, int]] = []

    def argv(run: RunConfig, attempt: int) -> list[str]:
        given.append((run, attempt))
        return fake_worker(run, attempt)

    events = supervisor.Events(tmp_path / "events.jsonl", config.run_id)
    outcome = supervisor.supervise(
        config,
        events,
        tmp_path / "workers",
        plan_env("kill,kill,ok"),
        argv=argv,
        holds_checkpoint=lambda run_id: True,
    )
    assert (outcome.status, outcome.restarts) == ("run_complete", 2)
    assert given == [(config, 0), (config, 1), (config, 2)]
    # The worker's command line carries the whole `RunConfig`, the input included.
    for attempt in (0, 1, 2):
        command = supervisor.worker_argv(config, attempt)
        assert command[1:3] == ["-m", "eoa.runtime.worker"]
        assert RunConfig.from_json(json.loads(command[3])) == config
        assert command[4] == str(attempt)


def test_the_run_start_event_and_the_workers_logs_never_carry_the_input(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    config = with_input("events", "both", fault="T4")
    path = tmp_path / "events.jsonl"
    outcome = supervisor.supervise(
        config,
        supervisor.Events(path, config.run_id),
        tmp_path / "workers",
        plan_env("kill,ok"),
        argv=fake_worker,
        holds_checkpoint=lambda run_id: True,
    )
    assert outcome.status == "run_complete"
    start = supervisor.read_events(path)[0]
    assert list(start) == ["ts", "run_id", "event", *SEVEN[1:]]
    plain = dataclasses.replace(config, amount_cents=None, recipient=None)
    assert {name: start[name] for name in SEVEN} == plain.to_json()
    written = path.read_text(encoding="utf-8")
    logs = sorted((tmp_path / "workers").glob("*.log"))
    assert len(logs) == 2
    for text in (written, *(log.read_text(encoding="utf-8") for log in logs)):
        assert RECIPIENT not in text
        assert "amount_cents" not in text and "recipient" not in text


# A worker of its own process, on the stand-ins of this module: the first attempt dies as at T4,
# the second is given another amount, so the decorator refuses the intent it reads back. The
# exception leaves the process as it leaves `python -m eoa.runtime.worker`.
FAILING_WORKER = """
import dataclasses, json, sys
sys.path.insert(0, sys.argv[1])
import test_run_input as inputs
from eoa.services.contract import RunConfig
config = RunConfig.from_json(json.loads(sys.argv[2]))
stack = inputs.Stack()
try:
    stack.attempt(config, 0)
except inputs.Died:
    pass
stack.attempt(dataclasses.replace(config, amount_cents=config.amount_cents + 1), 1)
"""


def test_the_log_of_a_worker_that_ended_by_an_exception_does_not_hold_the_recipient(
    tmp_path: Path,
) -> None:
    """#169, AC9: the traceback of `IntentMismatch`, in the worker's own log file."""
    config = with_input("mismatch", "both", "exit", fault="T4")
    path, logs = tmp_path / "events.jsonl", tmp_path / "workers"
    folder = str(Path(__file__).resolve().parent)

    def argv(run: RunConfig, attempt: int) -> list[str]:
        return [sys.executable, "-c", FAILING_WORKER, folder, json.dumps(run.to_json())]

    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
    outcome = supervisor.supervise(
        config,
        supervisor.Events(path, config.run_id),
        logs,
        env,
        argv=argv,
        holds_checkpoint=lambda run_id: True,
    )
    assert outcome.status == "run_failed"
    written = [log.read_text(encoding="utf-8") for log in sorted(logs.glob("*.log"))]
    assert written, "the worker's log is kept"
    for log in written:
        assert "Traceback" in log and "IntentMismatch" in log
        assert RECIPIENT not in log
    assert RECIPIENT not in path.read_text(encoding="utf-8")


def host(tmp_path: Path, fake_worker: Any, env: dict[str, str]) -> agent_host.AgentHost:
    return agent_host.AgentHost(
        tmp_path / "agent-host",
        env,
        argv=fake_worker,
        services=lambda: {"payments": "ok", "email": "ok"},
        holds_checkpoint=lambda run_id: True,
    )


def test_the_agent_host_runs_a_run_with_an_input_and_its_events_hold_none_of_it(
    tmp_path: Path, fake_worker: Any, plan_env: Env
) -> None:
    config = with_input("host", "both", fault="T4")
    agent = host(tmp_path, fake_worker, plan_env("kill,ok"))
    status, _kind, body = agent.run(json.dumps(config.to_json()).encode())
    assert (status, json.loads(body)) == (
        200,
        {"run_id": config.run_id, "status": "run_complete", "restarts": 1},
    )
    status, _kind, events = agent.events(config.run_id)
    assert status == 200 and b'"run_start"' in events
    for absent in (RECIPIENT, "amount_cents", "recipient"):
        assert absent.encode() not in events + body


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("recipient", "nobody@nowhere"),
        ("recipient", "Name <angle@example.org>"),
        ("amount_cents", 7654321),
        ("amount_cents", None),
    ],
)
def test_the_agent_host_refuses_an_invalid_input_without_repeating_it(
    tmp_path: Path, fake_worker: Any, plan_env: Env, field: str, value: object
) -> None:
    config = with_input("refused", fault="none")
    agent = host(tmp_path, fake_worker, plan_env("ok"))
    status, _kind, body = agent.run(json.dumps({**config.to_json(), field: value}).encode())
    assert status == 422
    message = json.loads(body)["error"]
    assert field in message
    assert RECIPIENT not in message and str(AMOUNT) not in message
    if value is not None:
        assert str(value) not in message
    # Nothing was run: no worker, no events.
    assert agent.events(config.run_id)[0] == 404


# --- the worker's own output, through `main` --------------------------------------------------


@pytest.fixture
def stubbed_postgres(monkeypatch: pytest.MonkeyPatch) -> Stack:
    """What `worker.main` needs here: the runtime's Postgres module and the two clients.

    psycopg needs libpq, which the unit tier lacks, so the module is a stub that gives the
    stack's in-memory checkpointer and intent log.
    """
    stack = Stack()
    clients = {"http://payments": stack.payments, "http://email": stack.email}

    @contextmanager
    def open_saver(dsn: str) -> Iterator[KillableSaver]:
        yield stack.saver

    @contextmanager
    def open_intents(dsn: str) -> Iterator[MemoryIntentStore]:
        yield stack.intents

    postgres = types.ModuleType("eoa.runtime.postgres")
    postgres.open_saver = open_saver
    postgres.open_intents = open_intents
    monkeypatch.setitem(sys.modules, "eoa.runtime.postgres", postgres)
    monkeypatch.setattr(worker, "ServiceClient", lambda url: clients[url])
    monkeypatch.setenv("EOA_PG_DSN", "postgresql://stubbed")
    monkeypatch.setenv("EOA_PAYMENTS_URL", "http://payments")
    monkeypatch.setenv("EOA_EMAIL_URL", "http://email")
    return stack


@pytest.mark.parametrize("fix", FIXES)
def test_ac2_main_reads_the_input_from_its_command_line_and_prints_none_of_it(
    fix: str, stubbed_postgres: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    config = with_input("main", fix, fault="none")
    assert worker.main([supervisor.worker_argv(config, 0)[3], "0"]) == 0
    assert stubbed_postgres.payments.args() == [charge_args(AMOUNT)]
    assert stubbed_postgres.email.args() == [email_args(AMOUNT, RECIPIENT)]
    printed = capsys.readouterr()
    assert json.loads(printed.out.strip().splitlines()[-1])["done"] is True
    for text in (printed.out, printed.err):
        assert RECIPIENT not in text and str(AMOUNT) not in text
        assert "amount_cents" not in text and "recipient" not in text
    assert invoked == [ScriptedChatModel]
