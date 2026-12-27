"""The intent log, the worker's binding and its re-submission rule, on Postgres (ticket 4.3).

Each test runs the worker itself, `python -m eoa.runtime.worker <run config> <attempt>`, as the
supervisor does, against the real payments and email services and the Postgres checkpointer,
then reads what is durable: the ledgers, the intent table, and the thread's checkpoints.

- AC8: what each fix value turns on. `none`: no key is sent and the ledger's `idempotency_key`
  is NULL. `server`: the key is sent and no intent row is written. `client` and `both`: every
  call has its intent row. The services' variants stay at their defaults: the criterion needs
  the key sent, not deduplicated (that is ticket 4.2's).
- AC9: the intent table exists before any worker of this module runs, since the agent host the
  runner starts beside the tests created it; creating it again changes nothing; and in an empty
  schema the same statement creates the table ADR 0007 states.
- AC3 and AC5 on Postgres: a committed intent gives its stored result to a resumed worker, and
  an intent left `intended` stops the worker with `UnknownOutcome` before any call.
- AC12: under `exit`, a run whose `charge` call ends once by an ordinary error (an HTTP 500
  from a stand-in for the payments service) resumes at `charge` with the same key, and ends.
- AC13: the supervisor's `worker_start` and `restart` events carry the `resume` the restarted
  worker then reports: `invoke_none` for that thread, `resubmit` for an empty one under `async`.
- The run's input (ticket 5.2, #166; ADR 0005, amended 2026-12-26): a run whose `RunConfig`
  carries `amount_cents` and `recipient` charges that amount and emails that recipient under
  each fix value; after a crash at T4 under each durability every attempt sends the same
  arguments and none is refused; and neither the run's events nor its workers' logs hold the
  input.

`make it` runs this module in the Compose stack's runner, `allinone it` beside the services and
the agent host. It skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` names
the Postgres database the services and the checkpointer use.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import os
import signal
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg"))

if HAVE_DEPS:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row

    from eoa.effects.intents import INTENT_COLUMNS, INTENT_TABLE, Intent, IntentTransitionError
    from eoa.effects.key import logical_step_key
    from eoa.runtime import supervisor
    from eoa.services import contract, email, payments
    from eoa.services.client import ServiceClient
    from eoa.services.contract import IDEMPOTENCY_HEADER, RunConfig
    from eoa.services.ledger import Effect, args_hash
    from eoa.workloads import w1

DSN_ENV = "EOA_PG_DSN"
SRC = Path(__file__).resolve().parents[2] / "src"
WORKER_TIMEOUT_S = 60
CHARGE_ARGS = {"amount_cents": 1250}
# The columns of the intent table, as `information_schema` names their types (ADR 0007).
COLUMN_TYPES = {
    "idempotency_key": ("text", "NO"),
    "run_id": ("text", "NO"),
    "tool": ("text", "NO"),
    "args_hash": ("text", "NO"),
    "state": ("text", "NO"),
    "result": ("jsonb", "YES"),
    "intended_at": ("timestamp with time zone", "NO"),
    "committed_at": ("timestamp with time zone", "YES"),
}


@pytest.fixture(scope="module")
def dsn() -> str:
    """The database of the stack. It creates the checkpointer's and the ledgers' tables as the
    other modules do, and not the intent table: AC9 shows the agent host did."""
    if not HAVE_DEPS:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    for service in contract.SERVICES:  # a missing address fails, it never skips
        contract.service_url(service, os.environ)
    from eoa.runtime.postgres import setup

    setup(url)
    payments.ensure_ledger(url)
    email.ensure_ledger(url)
    return url


def worker_env(**overrides: str) -> dict[str, str]:
    path = os.environ.get("PYTHONPATH")
    python_path = os.pathsep.join([str(SRC)] + ([path] if path else []))
    return {**os.environ, "PYTHONPATH": python_path, **overrides}


def run_worker(
    config: RunConfig, attempt: int, **overrides: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "eoa.runtime.worker", json.dumps(config.to_json()), str(attempt)],
        capture_output=True,
        text=True,
        timeout=WORKER_TIMEOUT_S,
        check=False,
        env=worker_env(**overrides),
    )


def new_config(fix: str, durability: str = "sync", fault: str = "none") -> RunConfig:
    return RunConfig(
        run_id=f"fx-{fix}-{fault}-{durability}-{uuid.uuid4().hex[:10]}",
        durability=durability,
        fault=fault,
        fix=fix,
    )


def keys_of(run_id: str) -> tuple[str, str]:
    """The keys of W1's two calls: `charge` in step 2 and `notify` in step 3, each index 0."""
    return (
        logical_step_key(run_id, 2, "charge", ("__pregel_pull", "charge"), 0),
        logical_step_key(run_id, 3, "notify", ("__pregel_pull", "notify"), 0),
    )


def ledgers(dsn: str, run_id: str) -> tuple[list[Effect], list[Effect]]:
    return payments.ledger(dsn).effects(run_id), email.ledger(dsn).effects(run_id)


def intent_rows(dsn: str, run_id: str) -> list[dict[str, Any]]:
    """The run's rows of the intent table, in the order they were written."""
    query = sql.SQL("SELECT * FROM {} WHERE run_id = %s ORDER BY intended_at").format(
        sql.Identifier(INTENT_TABLE)
    )
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        return conn.execute(query, (run_id,)).fetchall()


def table_shape(dsn: str, schema: str = "public") -> tuple[int | None, dict[str, tuple[str, str]]]:
    """The intent table's object id (`None` without a table) and its columns, in `schema`."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        found = conn.execute(
            "SELECT c.oid::bigint FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = %s AND c.relname = %s AND c.relkind = 'r'",
            (schema, INTENT_TABLE),
        ).fetchone()
        columns = conn.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
            " WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
            (schema, INTENT_TABLE),
        ).fetchall()
    return (found[0] if found else None), {name: (kind, null) for name, kind, null in columns}


def checkpoint_steps(dsn: str, run_id: str) -> list[int]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT (metadata->>'step')::int FROM checkpoints"
            " WHERE thread_id = %s AND checkpoint_ns = '' ORDER BY 1",
            (run_id,),
        ).fetchall()
    return [step for (step,) in rows]


def last_json(text: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(text.strip().splitlines()[-1])
    return data


# --- AC9: the table's creation ----------------------------------------------------------------


def test_ac9_the_intent_table_exists_before_any_worker_of_this_module_runs(dsn: str) -> None:
    # Nothing here created it: the agent host did at its start, beside the checkpointer's
    # schema (`agent_host.serve`), and the runner starts the tests once that host is healthy.
    oid, columns = table_shape(dsn)
    assert oid is not None, "the agent host of the stack did not create the intent table"
    assert columns == COLUMN_TYPES
    assert list(columns) == [name for name, _ in INTENT_COLUMNS]


def test_ac9_a_second_creation_changes_nothing(dsn: str) -> None:
    from eoa.runtime.postgres import ensure_intent_table, open_intents

    run_id = f"fx-ac9-{uuid.uuid4().hex[:10]}"
    with open_intents(dsn) as intents:
        intents.intend(f"key-{run_id}", run_id, "payments.charge", args_hash(CHARGE_ARGS))
    before = (table_shape(dsn), intent_rows(dsn, run_id))
    assert len(before[1]) == 1
    # What a second start of the agent host does, twice.
    ensure_intent_table(dsn)
    ensure_intent_table(dsn)
    assert (table_shape(dsn), intent_rows(dsn, run_id)) == before


@pytest.fixture
def empty_schema(dsn: str) -> Iterator[tuple[str, str]]:
    """A schema of this test alone, and a connection string whose tables are made in it."""
    schema = f"eoa_fx_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        yield schema, make_conninfo(dsn, options=f"-c search_path={schema}")
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_ac9_in_an_empty_schema_the_table_is_created_once_as_adr_0007_states_it(
    empty_schema: tuple[str, str],
) -> None:
    from eoa.runtime.postgres import ensure_intent_table, open_intents

    schema, scoped = empty_schema
    assert table_shape(scoped, schema) == (None, {})
    ensure_intent_table(scoped)
    created = table_shape(scoped, schema)
    assert created[0] is not None and created[1] == COLUMN_TYPES
    ensure_intent_table(scoped)
    assert table_shape(scoped, schema) == created
    # The store's two transitions on that table, and no other.
    with open_intents(scoped) as intents:
        row, written = intents.intend("k", "run-1", "payments.charge", "h")
        assert written and row == Intent("k", "run-1", "payments.charge", "h", "intended", None)
        assert intents.intend("k", "run-2", "email.send", "other") == (row, False)
        intents.commit("k", {"effect_id": 7})
        held, written = intents.intend("k", "run-1", "payments.charge", "h")
        assert not written
        assert held == Intent("k", "run-1", "payments.charge", "h", "committed", {"effect_id": 7})
        for key in ("k", "absent"):
            with pytest.raises(IntentTransitionError, match=key):
                intents.commit(key, {"effect_id": 8})
        assert intents.intend("k", "run-1", "payments.charge", "h") == (held, False)
    # The table's own checks: the key is unique, and a row holds a result exactly when it is
    # committed.
    table = sql.Identifier(INTENT_TABLE)
    insert = sql.SQL(
        "INSERT INTO {} (idempotency_key, run_id, tool, args_hash, state) VALUES (%s, 'r', 't',"
        " 'h', %s)"
    ).format(table)
    with psycopg.connect(scoped, autocommit=True) as conn:
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(insert, ("k", "intended"))
        for state in ("committed", "unknown"):
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(insert, ("k2", state))
        (times,) = conn.execute(
            sql.SQL("SELECT committed_at >= intended_at FROM {}").format(table)
        ).fetchall()
        assert times == (True,)


# --- AC8: what each fix value turns on --------------------------------------------------------


@pytest.mark.parametrize("fix", ["none", "client", "server", "both"])
def test_ac8_each_fix_value_turns_on_its_key_and_its_intents(dsn: str, fix: str) -> None:
    config = new_config(fix)
    done = run_worker(config, 0)
    assert done.returncode == 0, done.stderr
    final = last_json(done.stdout)
    assert (final["resume"], final["done"]) == ("start", True), final
    charges, sends = ledgers(dsn, config.run_id)
    assert (len(charges), len(sends)) == (1, 1)
    (charge,), (send,) = charges, sends
    assert (final["charge_id"], final["email_id"]) == (charge.effect_id, send.effect_id)
    rows = intent_rows(dsn, config.run_id)
    charge_key, notify_key = keys_of(config.run_id)
    if fix == "none":
        # The binding of v0.1.0: no `Idempotency-Key` reached the services.
        assert (charge.idempotency_key, send.idempotency_key) == (None, None)
    else:
        # The key each service stored is the one it received.
        assert (charge.idempotency_key, send.idempotency_key) == (charge_key, notify_key)
    if fix in ("none", "server"):
        assert rows == []
        return
    # One committed intent per call, holding the service's reply and the service's hash.
    assert [(row["idempotency_key"], row["tool"], row["state"]) for row in rows] == [
        (charge_key, "payments.charge", "committed"),
        (notify_key, "email.send", "committed"),
    ]
    for row, effect in zip(rows, (charge, send), strict=True):
        assert row["run_id"] == config.run_id
        assert row["args_hash"] == effect.args_hash
        assert Effect.from_json(row["result"]) == effect
        assert row["committed_at"] >= row["intended_at"]


# --- AC3 and AC5 on Postgres ------------------------------------------------------------------


@pytest.mark.parametrize("fix", ["client", "both"])
def test_ac3_a_worker_resumed_after_t4_gets_the_stored_result_and_makes_no_call(
    dsn: str, fix: str
) -> None:
    config = new_config(fix, "sync", "T4")
    died = run_worker(config, 0)
    assert died.returncode == -signal.SIGKILL, (died.returncode, died.stdout, died.stderr)
    # The call returned before the kill: its effect and its committed intent are durable.
    (charge,), sends = ledgers(dsn, config.run_id)
    assert sends == []
    (row,) = intent_rows(dsn, config.run_id)
    assert (row["idempotency_key"], row["state"]) == (keys_of(config.run_id)[0], "committed")
    resumed = run_worker(config, 1)
    assert resumed.returncode == 0, resumed.stderr
    final = last_json(resumed.stdout)
    assert (final["resume"], final["done"]) == ("invoke_none", True), final
    # `charge` ran again from its checkpoint and made no second call: one charge, not two.
    charges, sends = ledgers(dsn, config.run_id)
    assert (len(charges), len(sends)) == (1, 1)
    assert final["charge_id"] == charge.effect_id
    assert [r["state"] for r in intent_rows(dsn, config.run_id)] == ["committed", "committed"]


def test_ac5_an_intent_left_intended_stops_the_worker_before_any_call(dsn: str) -> None:
    from eoa.runtime.postgres import open_intents

    config = new_config("client")
    charge_key = keys_of(config.run_id)[0]
    # What a worker that died between its intent's commit and its reply leaves.
    with open_intents(dsn) as intents:
        intents.intend(charge_key, config.run_id, "payments.charge", args_hash(CHARGE_ARGS))
    stopped = run_worker(config, 0)
    assert stopped.returncode not in (0, -signal.SIGKILL), stopped.stdout
    assert "UnknownOutcome" in stopped.stderr and charge_key in stopped.stderr
    assert ledgers(dsn, config.run_id) == ([], [])
    (row,) = intent_rows(dsn, config.run_id)
    assert (row["state"], row["result"], row["committed_at"]) == ("intended", None, None)


# --- AC12 and AC13: the re-submission rule ----------------------------------------------------


class FailingPayments:
    """A stand-in for the payments service: it answers every call with HTTP 500.

    An ordinary error for the worker: not a connection error, so `TOOL_RETRY` does not retry
    it, the graph raises, and the worker exits non-zero without a SIGKILL.
    """

    def __init__(self) -> None:
        self.keys: list[str | None] = []
        keys = self.keys

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                keys.append(self.headers.get(IDEMPOTENCY_HEADER))
                body = b'{"detail": "the stand-in fails every call"}'
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                """Write no access log: the test reads `keys`."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever)

    def __enter__(self) -> FailingPayments:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


@pytest.fixture
def failing_payments() -> Iterator[FailingPayments]:
    with FailingPayments() as stand_in:
        yield stand_in


def test_ac12_under_exit_a_run_whose_charge_failed_once_resumes_at_charge_with_the_same_key(
    dsn: str, failing_payments: FailingPayments
) -> None:
    config = new_config("server", "exit")
    charge_key, notify_key = keys_of(config.run_id)
    # Attempt 0: `plan` runs, `charge` sends its call, and the call ends by an HTTP 500.
    failed = run_worker(config, 0, EOA_PAYMENTS_URL=failing_payments.url)
    assert failed.returncode not in (0, -signal.SIGKILL), (failed.returncode, failed.stdout)
    assert "HTTPStatusError" in failed.stderr
    assert failing_payments.keys == [charge_key]
    assert ledgers(dsn, config.run_id) == ([], [])
    # Under `exit` an error exit saves the checkpoint the failed step starts from (ADR 0007,
    # Section 3): the thread is not empty, as it is after a SIGKILL.
    assert checkpoint_steps(dsn, config.run_id) == [1]
    # Asked as the supervisor asks it: its own probe, on its bounded connection.
    assert supervisor.checkpoint_probe({DSN_ENV: dsn})(config.run_id)
    # Attempt 1, on the real service: the rule resumes the thread instead of submitting the
    # input again.
    resumed = run_worker(config, 1)
    assert resumed.returncode == 0, resumed.stderr
    final = last_json(resumed.stdout)
    assert (final["resume"], final["done"]) == ("invoke_none", True), final
    # `charge` ran at step 2 again: the key the ledger holds is the key the failed call sent.
    # Submitted again, the input would have put `plan` at a later step, for which the scripted
    # model holds no decision (`ScriptError`), and `charge` under another key.
    assert "ScriptError" not in resumed.stderr
    (charge,), (send,) = ledgers(dsn, config.run_id)
    assert charge.idempotency_key == charge_key == failing_payments.keys[0]
    assert send.idempotency_key == notify_key
    assert failing_payments.keys == [charge_key], "the model was asked again and charge re-sent"


def supervise(
    config: RunConfig, tmp_path: Path, first_attempt: list[str]
) -> tuple[supervisor.Outcome, list[dict[str, Any]], dict[str, Any]]:
    """The run under the real supervisor and its default probe; attempt 0 is `first_attempt`.

    Returns the outcome, the events, and the last line of the restarted worker's log.
    """

    def argv(run: RunConfig, attempt: int) -> list[str]:
        return first_attempt if attempt == 0 else supervisor.worker_argv(run, attempt)

    events = supervisor.Events(tmp_path / "events.jsonl", config.run_id)
    outcome = supervisor.supervise(
        config, events, tmp_path / "logs", worker_env(), argv=argv, timeout_s=WORKER_TIMEOUT_S
    )
    log = (tmp_path / "logs" / f"{config.run_id}-1.log").read_text(encoding="utf-8")
    return outcome, supervisor.read_events(events.path), last_json(log)


def resume_fields(events: list[dict[str, Any]]) -> list[tuple[str, int, str]]:
    return [
        (event["event"], event["attempt"], event["resume"])
        for event in events
        if event["event"] in ("worker_start", "restart")
    ]


def test_ac13_after_an_error_exit_under_exit_the_events_and_the_worker_say_invoke_none(
    dsn: str, failing_payments: FailingPayments, tmp_path: Path
) -> None:
    config = new_config("server", "exit")
    # Attempt 0 is the worker itself, with the payments address of the stand-in.
    first = ["env", f"EOA_PAYMENTS_URL={failing_payments.url}", *supervisor.worker_argv(config, 0)]
    outcome, events, last = supervise(config, tmp_path, first)
    assert outcome.to_json() == {"run_id": config.run_id, "status": "run_complete", "restarts": 1}
    (crash,) = [event for event in events if event["event"] == "crash"]
    assert crash["signal"] is None and crash["exit"] not in (0, None), crash
    # The supervisor asked the checkpointer what the thread held once the worker was reaped.
    assert resume_fields(events) == [
        ("worker_start", 0, "start"),
        ("restart", 1, "invoke_none"),
        ("worker_start", 1, "invoke_none"),
    ]
    assert (last["attempt"], last["resume"], last["done"]) == (1, "invoke_none", True), last
    (charge,), (_send,) = ledgers(dsn, config.run_id)
    assert charge.idempotency_key == keys_of(config.run_id)[0]
    assert failing_payments.keys == [charge.idempotency_key]


def test_ac13_for_an_empty_thread_under_async_the_events_and_the_worker_say_resubmit(
    dsn: str, tmp_path: Path
) -> None:
    config = new_config("none", "async")
    # Attempt 0 ends by an error before it reaches the thread: nothing is saved.
    first = [sys.executable, "-c", "import sys; sys.exit(3)"]
    outcome, events, last = supervise(config, tmp_path, first)
    assert outcome.to_json() == {"run_id": config.run_id, "status": "run_complete", "restarts": 1}
    (crash,) = [event for event in events if event["event"] == "crash"]
    assert (crash["exit"], crash["signal"]) == (3, None)
    assert resume_fields(events) == [
        ("worker_start", 0, "start"),
        ("restart", 1, "resubmit"),
        ("worker_start", 1, "resubmit"),
    ]
    assert (last["attempt"], last["resume"], last["done"]) == (1, "resubmit", True), last
    charges, sends = ledgers(dsn, config.run_id)
    assert (len(charges), len(sends)) == (1, 1)


# --- the run's input (ticket 5.2, #166; ADR 0005, amended 2026-12-26) -------------------------

INPUT_AMOUNT = 4321
INPUT_RECIPIENT = "ada.lovelace+receipt@example.org"
# What a call refused for its arguments leaves in a worker's output: the decorator's error, the
# service's 422 `key_reused`, and the client's error for that status.
REFUSALS = ("IntentMismatch", "key_reused", "HTTPStatusError")


def input_config(fix: str, durability: str, fault: str) -> RunConfig:
    """A run with an input, as the application of ADR 0012 sends it."""
    config = new_config(fix, durability, fault)
    return dataclasses.replace(config, amount_cents=INPUT_AMOUNT, recipient=INPUT_RECIPIENT)


def set_variants(config: RunConfig) -> None:
    """Set each service's variants for the run, as the harness and the application do."""
    for name, wanted in config.service_variants().items():
        with ServiceClient(contract.service_url(name, os.environ)) as service:
            assert service.set_variants(config.run_id, wanted) == wanted


def script_hashes(amount_cents: int, recipient: str) -> tuple[str, str]:
    """The `args_hash` of the charge and of the email the scripted model decides for them."""
    charge, notify = w1.script(amount_cents, recipient)[("plan", w1.PLAN_STEP)]
    return args_hash(dict(charge.args)), args_hash(dict(notify.args))


def holds_no_input(*texts: str) -> None:
    for text in texts:
        assert INPUT_RECIPIENT not in text
        assert "amount_cents" not in text and "recipient" not in text


@pytest.mark.parametrize("fix", ["none", "client", "server", "both"])
def test_ac2_a_run_with_an_input_charges_its_amount_and_emails_its_recipient(
    dsn: str, fix: str
) -> None:
    config = input_config(fix, "sync", "none")
    set_variants(config)
    done = run_worker(config, 0)
    assert done.returncode == 0, done.stderr
    assert last_json(done.stdout)["done"] is True
    (charge,), (send,) = ledgers(dsn, config.run_id)
    assert (charge.args_hash, send.args_hash) == script_hashes(INPUT_AMOUNT, INPUT_RECIPIENT)
    holds_no_input(done.stdout, done.stderr)
    # A run without an input is given the two constants of the worker, as before.
    plain = new_config(fix)
    assert (plain.amount_cents, plain.recipient) == (None, None)
    set_variants(plain)
    assert run_worker(plain, 0).returncode == 0
    (charge,), (send,) = ledgers(dsn, plain.run_id)
    assert (charge.args_hash, send.args_hash) == script_hashes(1250, "customer@example.test")
    assert charge.args_hash == args_hash(CHARGE_ARGS)


@pytest.mark.parametrize("fix", ["none", "client", "server", "both"])
@pytest.mark.parametrize("durability", ["exit", "async", "sync"])
def test_ac3_with_an_input_every_attempt_at_t4_sends_the_same_arguments_and_none_is_refused(
    dsn: str, durability: str, fix: str
) -> None:
    config = input_config(fix, durability, "T4")
    # With `server` and `both` the services deduplicate by key, and would answer a key met
    # again with other arguments with 422 `key_reused` (ADR 0007, Section 4).
    set_variants(config)
    died = run_worker(config, 0)
    assert died.returncode == -signal.SIGKILL, (died.returncode, died.stdout, died.stderr)
    charge_hash, email_hash = script_hashes(INPUT_AMOUNT, INPUT_RECIPIENT)
    (charge,), sends = ledgers(dsn, config.run_id)
    assert (charge.args_hash, sends) == (charge_hash, [])
    resumed = run_worker(config, 1)
    assert resumed.returncode == 0, resumed.stderr
    final = last_json(resumed.stdout)
    assert final["done"] is True, final
    # Under `exit` the kill saved nothing and the input is submitted again; under `sync` the
    # thread resumes from its checkpoint; under `async` it is whichever the kill left.
    modes = {"exit": ["resubmit"], "sync": ["invoke_none"], "async": ["invoke_none", "resubmit"]}
    assert final["resume"] in modes[durability], final
    # Every call that reached a service, in either attempt, carries the run's input.
    charges, sends = ledgers(dsn, config.run_id)
    assert {effect.args_hash for effect in charges} == {charge_hash}
    assert [effect.args_hash for effect in sends] == [email_hash]
    # Without a fix the charge is made a second time, with the same arguments; with one, once.
    assert len(charges) == (2 if fix == "none" else 1)
    keys = (None, None) if fix == "none" else keys_of(config.run_id)
    assert {effect.idempotency_key for effect in charges} == {keys[0]}
    assert [effect.idempotency_key for effect in sends] == [keys[1]]
    for output in (died.stdout, died.stderr, resumed.stdout, resumed.stderr):
        assert not [refusal for refusal in REFUSALS if refusal in output], output
        holds_no_input(output)


def test_a_supervised_run_with_an_input_writes_it_to_no_event_and_no_worker_log(
    dsn: str, tmp_path: Path
) -> None:
    config = input_config("both", "sync", "T4")
    set_variants(config)
    outcome, events, last = supervise(config, tmp_path, supervisor.worker_argv(config, 0))
    assert outcome.to_json() == {"run_id": config.run_id, "status": "run_complete", "restarts": 1}
    assert (last["attempt"], last["resume"], last["done"]) == (1, "invoke_none", True), last
    # The workers were given the input, on their command line: one charge and one email of it.
    (charge,), (send,) = ledgers(dsn, config.run_id)
    assert (charge.args_hash, send.args_hash) == script_hashes(INPUT_AMOUNT, INPUT_RECIPIENT)
    # `run_start` carries the seven fields it carried, and never the input.
    start = events[0]
    plain = dataclasses.replace(config, amount_cents=None, recipient=None)
    assert start["event"] == "run_start"
    carried = {name: value for name, value in start.items() if name not in ("ts", "event")}
    assert carried == plain.to_json()
    logs = sorted((tmp_path / "logs").glob(f"{config.run_id}-*.log"))
    assert len(logs) == 2
    holds_no_input(
        (tmp_path / "events.jsonl").read_text(encoding="utf-8"),
        *(log.read_text(encoding="utf-8") for log in logs),
    )


# --- the probe's bounds, and a probe that fails (the review of PR #148) -----------------------


def probe_conninfo(dsn: str, statement_timeout_s: float) -> str:
    from eoa.runtime.postgres import bounded_conninfo

    return bounded_conninfo(
        dsn,
        connect_timeout_s=supervisor.PROBE_CONNECT_TIMEOUT_S,
        statement_timeout_s=statement_timeout_s,
    )


def test_the_probe_s_connection_carries_its_two_bounds_and_the_server_keeps_one(dsn: str) -> None:
    from eoa.runtime.postgres import open_saver

    with open_saver(probe_conninfo(dsn, supervisor.PROBE_STATEMENT_TIMEOUT_S)) as saver:
        asked = saver.conn.info.get_parameters()
        assert asked["connect_timeout"] == str(supervisor.PROBE_CONNECT_TIMEOUT_S) == "5"
        shown = saver.conn.execute("SHOW statement_timeout").fetchone()
        assert shown == {"statement_timeout": "10s"}
    # The worker's own connection is as it was: no bound of the probe reaches it.
    with open_saver(dsn) as saver:
        assert "connect_timeout" not in saver.conn.info.get_parameters()
        assert saver.conn.execute("SHOW statement_timeout").fetchone() == {"statement_timeout": "0"}


def test_a_statement_past_the_probe_s_bound_is_ended_by_the_server(dsn: str) -> None:
    from eoa.runtime.postgres import open_saver

    with (
        open_saver(probe_conninfo(dsn, 0.2)) as saver,
        pytest.raises(psycopg.errors.QueryCanceled, match="statement timeout"),
    ):
        saver.conn.execute("SELECT pg_sleep(5)")
    assert issubclass(psycopg.errors.QueryCanceled, psycopg.OperationalError)


def away(dsn: str) -> str:
    """The address of a Postgres that is not there: a port of this host nothing listens on."""
    return make_conninfo(dsn, host="127.0.0.1", port="1")


def test_a_probe_that_cannot_reach_postgres_writes_resume_null_and_the_worker_decides(
    dsn: str, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The supervisor's Postgres is away at the restart; the worker's is there.

    The run is not failed by the probe: its events carry `resume` `null`, the worker reads the
    thread itself, and its last line says what it did.
    """
    config = new_config("none", "async")

    def argv(run: RunConfig, attempt: int) -> list[str]:
        if attempt == 0:  # ends by an error before it reaches the thread: nothing is saved
            return [sys.executable, "-c", "import sys; sys.exit(3)"]
        return ["env", f"{DSN_ENV}={dsn}", *supervisor.worker_argv(run, attempt)]

    events = supervisor.Events(tmp_path / "events.jsonl", config.run_id)
    outcome = supervisor.supervise(
        config,
        events,
        tmp_path / "logs",
        worker_env(**{DSN_ENV: away(dsn)}),
        argv=argv,
        timeout_s=WORKER_TIMEOUT_S,
    )
    assert outcome.to_json() == {"run_id": config.run_id, "status": "run_complete", "restarts": 1}
    assert resume_fields(supervisor.read_events(events.path)) == [
        ("worker_start", 0, "start"),
        ("restart", 1, None),
        ("worker_start", 1, None),
    ]
    last = last_json((tmp_path / "logs" / f"{config.run_id}-1.log").read_text(encoding="utf-8"))
    assert (last["attempt"], last["resume"], last["done"]) == (1, "resubmit", True), last
    err = capfd.readouterr().err
    assert f"supervisor: run {config.run_id}: " in err and "OperationalError" in err, err
    charges, sends = ledgers(dsn, config.run_id)
    assert (len(charges), len(sends)) == (1, 1)


def test_with_postgres_away_for_good_the_run_ends_run_failed_at_the_restart_limit(
    dsn: str, tmp_path: Path
) -> None:
    """Neither the probe nor a worker reaches Postgres: the run ends as it did in v0.1.0.

    Each worker exits by the error of its own connect and is restarted, to the limit; the run
    has its end event and `supervise` returns its outcome.
    """
    config = new_config("none", "async")
    events = supervisor.Events(tmp_path / "events.jsonl", config.run_id)
    outcome = supervisor.supervise(
        config,
        events,
        tmp_path / "logs",
        worker_env(**{DSN_ENV: away(dsn)}),
        timeout_s=WORKER_TIMEOUT_S,
    )
    assert outcome.to_json() == {"run_id": config.run_id, "status": "run_failed", "restarts": 3}
    written = supervisor.read_events(events.path)
    assert resume_fields(written) == [
        ("worker_start", 0, "start"),
        *[(name, attempt, None) for attempt in (1, 2, 3) for name in ("restart", "worker_start")],
    ]
    crashes = [event for event in written if event["event"] == "crash"]
    assert len(crashes) == 4 and all(crash["signal"] is None for crash in crashes), crashes
    assert (written[-1]["event"], written[-1]["reason"]) == ("run_failed", "restart limit")
    assert ledgers(dsn, config.run_id) == ([], [])
