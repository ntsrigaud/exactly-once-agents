"""What each fix value turns on in the worker's tools (ticket 4.3, AC6 to AC8; ADR 0007).

W1 runs to its end on an in-memory checkpointer, with its tools bound by the worker's own
function, `worker.bind_tools`, to two service-client stand-ins that keep what each call would
put on the wire: the `args` and the key (`None` when no `Idempotency-Key` header is sent).

- AC8: with fix `none` the tools are those of v0.1.0 and no key is sent; with `server` the key
  is sent and no intent is written; with `client` and `both` every call has its intent.
- AC7: an intent's `args_hash` is the hash of the service model's dump of what was sent.
- AC6: `bind_tools` hands `after_intent` to the decorator, and `worker.main` gives none.

`tests/integration/test_effects.py` shows the same on the real services and Postgres.
"""

from __future__ import annotations

import json
import sys
import types
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from eoa.effects import Effectful, MemoryIntentStore, Switches
from eoa.effects.key import logical_step_key
from eoa.runtime import worker
from eoa.runtime.crashpoints import CrashPointSaver
from eoa.services.app import ARGS
from eoa.services.contract import FIXES, TOOLS, RunConfig
from eoa.services.ledger import Effect, MemoryLedger, args_hash
from eoa.workloads import w1

CHARGE_ARGS = {"amount_cents": 1250}
EMAIL_ARGS = {
    "to": "customer@example.test",
    "subject": "Payment received",
    "body": "We charged 1250 cents to your card.",
}


class MemoryCrashSaver(CrashPointSaver, InMemorySaver):
    """The in-memory checkpointer with the crash points' hooks."""


class Client:
    """A `ServiceClient` stand-in: `call` keeps the arguments and the key, then records."""

    def __init__(self, service: str) -> None:
        self.ledger = MemoryLedger(TOOLS[service])
        self.sent: list[tuple[dict[str, Any], str | None]] = []

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def call(self, run_id: str, args: Mapping[str, Any], key: str | None = None) -> Effect:
        self.sent.append((dict(args), key))
        return self.ledger.record(run_id, args, key)


def run_config(fix: str) -> RunConfig:
    return RunConfig(run_id=f"bind-{fix}", durability="sync", fault="none", fix=fix)


def keys_of(config: RunConfig) -> tuple[str, str]:
    """The keys of W1's two calls: `charge` in step 2 and `notify` in step 3, each index 0."""
    charge = logical_step_key(config.run_id, 2, "charge", ("__pregel_pull", "charge"), 0)
    notify = logical_step_key(config.run_id, 3, "notify", ("__pregel_pull", "notify"), 0)
    return charge, notify


def run_w1(
    config: RunConfig, store: MemoryIntentStore | None, **hook: Any
) -> tuple[Client, Client, dict[str, Any]]:
    payments, email = Client("payments"), Client("email")
    tools = worker.bind_tools(config, payments, email, store, **hook)
    final = worker.run(config, 0, MemoryCrashSaver(), tools)
    return payments, email, final


# --- the switches -----------------------------------------------------------------------------


def test_the_switches_of_each_fix_value_are_those_of_adr_0007s_table() -> None:
    assert FIXES == ("none", "client", "server", "both")
    assert {fix: worker.switches_of(fix) for fix in FIXES[1:]} == {
        "client": Switches(intent_log=True, read_back=True, server_dedup=False),
        "server": Switches(intent_log=False, read_back=False, server_dedup=True),
        "both": Switches(intent_log=True, read_back=True, server_dedup=True),
    }
    # Each agrees with the variants the harness sets on the services for the same fix value.
    for fix in FIXES[1:]:
        variants = run_config(fix).service_variants()["payments"]
        switches = worker.switches_of(fix)
        assert (switches.read_back, switches.server_dedup) == (
            variants.readback == "on",
            variants.dedup == "on",
        )
    for fix in ("none", "all"):
        with pytest.raises(ValueError, match=fix):
            worker.switches_of(fix)


# --- AC8 --------------------------------------------------------------------------------------


def test_ac8_with_fix_none_the_tools_are_those_of_v0_1_0_and_no_key_is_sent() -> None:
    config = run_config("none")
    store = MemoryIntentStore()
    payments, email, final = run_w1(config, store)
    assert final["done"] is True
    # The wire of v0.1.0: the arguments, and no `Idempotency-Key`.
    assert payments.sent == [(CHARGE_ARGS, None)]
    assert email.sent == [(EMAIL_ARGS, None)]
    assert [effect.idempotency_key for effect in payments.ledger.effects(config.run_id)] == [None]
    # The intent log is neither read nor written.
    assert store.rows() == []
    # The tools are the v0.1.0 binding itself, not a decorator that does nothing.
    tools = worker.bind_tools(config, payments, email)
    plain = worker.http_tools(payments, email)
    assert tools.charge.__qualname__ == plain.charge.__qualname__ == "http_tools.<locals>.charge"
    assert tools.notify.__qualname__ == plain.notify.__qualname__ == "http_tools.<locals>.notify"


def test_ac8_with_fix_server_the_key_is_sent_and_no_intent_is_written() -> None:
    config = run_config("server")
    store = MemoryIntentStore()
    payments, email, final = run_w1(config, store)
    charge_key, notify_key = keys_of(config)
    assert final["done"] is True
    assert payments.sent == [(CHARGE_ARGS, charge_key)]
    assert email.sent == [(EMAIL_ARGS, notify_key)]
    assert store.rows() == []
    # A `server` run needs no store at all.
    assert run_w1(config, None)[0].sent == [(CHARGE_ARGS, charge_key)]


@pytest.mark.parametrize("fix", ["client", "both"])
def test_ac8_with_fix_client_and_both_every_call_has_its_key_and_its_intent(fix: str) -> None:
    config = run_config(fix)
    store = MemoryIntentStore()
    payments, email, final = run_w1(config, store)
    charge_key, notify_key = keys_of(config)
    assert final["done"] is True
    assert payments.sent == [(CHARGE_ARGS, charge_key)]
    assert email.sent == [(EMAIL_ARGS, notify_key)]
    (charge,) = payments.ledger.effects(config.run_id)
    (sent,) = email.ledger.effects(config.run_id)
    assert [
        (row.idempotency_key, row.run_id, row.tool, row.state, row.result) for row in store.rows()
    ] == [
        (charge_key, config.run_id, "payments.charge", "committed", charge.to_json()),
        (notify_key, config.run_id, "email.send", "committed", sent.to_json()),
    ]
    # The state holds the ids of the replies, as without the decorator.
    assert (final["charge_id"], final["email_id"]) == (charge.effect_id, sent.effect_id)


@pytest.mark.parametrize("fix", ["client", "both"])
def test_ac8_the_intent_log_needs_its_store(fix: str) -> None:
    with pytest.raises(ValueError, match="store"):
        worker.bind_tools(run_config(fix), Client("payments"), Client("email"))


# --- AC7 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("fix", ["client", "both"])
def test_ac7_an_intent_holds_the_hash_the_service_stores_for_the_same_call(fix: str) -> None:
    config = run_config(fix)
    store = MemoryIntentStore()
    payments, email, _ = run_w1(config, store)
    by_tool = {row.tool: row.args_hash for row in store.rows()}
    for service, client in (("payments", payments), ("email", email)):
        ((sent, _key),) = client.sent
        # The service validates, dumps and hashes (`eoa.services.app`, `perform`).
        dumped = ARGS[service].model_validate(sent).model_dump()
        (effect,) = client.ledger.effects(config.run_id)
        assert by_tool[TOOLS[service]] == args_hash(dumped) == effect.args_hash


# --- AC6 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("fix", ["client", "both"])
def test_ac6_bind_tools_hands_the_hook_to_the_decorator(fix: str) -> None:
    config = run_config(fix)
    hooked: list[str] = []
    run_w1(config, MemoryIntentStore(), after_intent=hooked.append)
    assert hooked == list(keys_of(config))


# The hook each decorator `worker.main` made was given: reset by `main_env`.
HOOKS: list[Any] = []


class RecordingEffectful(Effectful):
    """The decorator, which notes the hook each instance was given."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        HOOKS.append(self.after_intent)


@pytest.fixture
def main_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """What `worker.main` needs to run here: stand-ins for the services and for Postgres.

    psycopg needs libpq, which the unit tier lacks, so the runtime's Postgres module is a stub
    that gives the in-memory checkpointer and the in-memory intent log, and notes each opening.
    """
    opened: list[str] = []
    store = MemoryIntentStore()
    clients = {"http://payments": Client("payments"), "http://email": Client("email")}

    @contextmanager
    def open_saver(dsn: str) -> Iterator[MemoryCrashSaver]:
        opened.append(f"saver {dsn}")
        yield MemoryCrashSaver()

    @contextmanager
    def open_intents(dsn: str) -> Iterator[MemoryIntentStore]:
        opened.append(f"intents {dsn}")
        yield store

    postgres = types.ModuleType("eoa.runtime.postgres")
    postgres.open_saver = open_saver
    postgres.open_intents = open_intents
    monkeypatch.setitem(sys.modules, "eoa.runtime.postgres", postgres)
    monkeypatch.setattr(worker, "ServiceClient", lambda url: clients[url])
    monkeypatch.setattr(worker, "Effectful", RecordingEffectful)
    monkeypatch.setenv("EOA_PG_DSN", "postgresql://stubbed")
    monkeypatch.setenv("EOA_PAYMENTS_URL", "http://payments")
    monkeypatch.setenv("EOA_EMAIL_URL", "http://email")
    HOOKS.clear()
    yield {"opened": opened, "store": store, "clients": clients}
    HOOKS.clear()


@pytest.mark.parametrize("fix", FIXES)
def test_ac6_main_gives_no_hook_and_opens_the_intent_log_only_when_the_fix_turns_it_on(
    fix: str,
    main_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = run_config(fix)
    bound: list[dict[str, Any]] = []
    bind_tools = worker.bind_tools

    def noting(*args: Any, **kwargs: Any) -> w1.Tools:
        bound.append(kwargs)
        return bind_tools(*args, **kwargs)

    monkeypatch.setattr(worker, "bind_tools", noting)
    assert worker.main([json.dumps(config.to_json()), "0"]) == 0
    # `main` names no hook, and no decorator it made holds one.
    assert bound == [{}]
    assert ([] if fix == "none" else [None]) == HOOKS
    logged = fix in ("client", "both")
    assert main_env["opened"] == ["saver postgresql://stubbed"] + (
        ["intents postgresql://stubbed"] if logged else []
    )
    assert len(main_env["store"].rows()) == (2 if logged else 0)
    sent_keys = [key for _args, key in main_env["clients"]["http://payments"].sent]
    assert sent_keys == ([None] if fix == "none" else [keys_of(config)[0]])
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert last == {
        "run_id": config.run_id,
        "attempt": 0,
        "resume": "start",
        "done": True,
        "charge_id": 1,
        "email_id": 1,
    }


def test_main_refuses_a_wrong_command_line_and_a_missing_dsn(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert worker.main([]) == 64
    assert "usage" in capsys.readouterr().err
    monkeypatch.delenv("EOA_PG_DSN", raising=False)
    assert worker.main([json.dumps(run_config("none").to_json()), "0"]) == 64
    assert "EOA_PG_DSN" in capsys.readouterr().err


# --- the wiring `main` and a test's worker share (ticket #153, AC4) ---------------------------


@pytest.mark.parametrize("fix", FIXES)
def test_the_wiring_of_main_takes_a_test_s_clients_its_binding_and_its_intent_log(
    fix: str, main_env: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """`run_wired` is what `main` runs once its command line is read, and a test's worker too.

    Such a worker (`tests/integration/test_reconcile.py`) gives what `main` cannot: how a
    client is opened (its timeout), the binding of the tools, and an intent log the fix value
    does not turn on. The rest is `main`'s: the checkpointer, the attempt, the line, the status.
    """
    config = run_config(fix)
    opened: list[str] = []
    bound: list[tuple[Any, ...]] = []

    def connect(url: str) -> Any:
        opened.append(url)
        return main_env["clients"][url]

    def bind(*given: Any) -> w1.Tools:
        bound.append(given)
        payments, email = given[1], given[2]
        switches = Switches(intent_log=True, read_back=False, server_dedup=True)
        return worker.keyed_tools(payments, email, Effectful(switches, main_env["store"]))

    env = {
        "EOA_PG_DSN": "postgresql://given",
        "EOA_PAYMENTS_URL": "http://payments",
        "EOA_EMAIL_URL": "http://email",
    }
    status = worker.run_wired(config, 0, env, connect=connect, intent_log=True, bind=bind)
    assert status == 0
    assert opened == ["http://payments", "http://email"]
    # The intent log is opened whatever the fix value, on the database of the `env` given.
    assert main_env["opened"] == ["saver postgresql://given", "intents postgresql://given"]
    payments, email = main_env["clients"]["http://payments"], main_env["clients"]["http://email"]
    assert bound == [(config, payments, email, main_env["store"])]
    # The tools that ran are the ones `bind` gave: a key and an intent under every fix value.
    assert [key for _args, key in payments.sent] == [keys_of(config)[0]]
    assert len(main_env["store"].rows()) == 2
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == {
        "run_id": config.run_id,
        "attempt": 0,
        "resume": "start",
        "done": True,
        "charge_id": 1,
        "email_id": 1,
    }


def test_the_wiring_refuses_an_environment_without_its_dsn(
    main_env: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"EOA_PAYMENTS_URL": "http://payments", "EOA_EMAIL_URL": "http://email"}
    assert worker.run_wired(run_config("none"), 0, env) == 64
    assert "EOA_PG_DSN" in capsys.readouterr().err
    assert main_env["opened"] == []
