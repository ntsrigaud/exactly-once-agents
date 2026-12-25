"""Reconcile on Postgres and the real services (ticket 4.4, #146; ADR 0007, Sections 3 and 6).

Each test runs workers as processes against the payments and email services and the Postgres
checkpointer, then reads what is durable: the ledgers, the intent table, the run's events and
each attempt's log.

- AC2: an intent left `intended` whose effect is in the ledger, read-back on: the restarted
  worker reads it back, commits the intent with that row and makes no call. One ledger row.
- AC3: read-back off, server dedup on: the restarted worker sends again with the same key and
  takes the stored reply. One ledger row.
- AC4: neither: under `sync` and under `exit`, every attempt of the run fails with
  `UnknownOutcome` for one key, no call is made, and the run ends `run_failed`.
- AC5: T1. A worker killed by SIGKILL after its intent is committed and before the request is
  sent; the restarted worker calls the tool once. One ledger row, under `client` and `both`.
- AC6: T3 (`lost_reply`) with fix `client`, `server` and `both`: one charge and one email.
- AC8: the limit of `client`. Under a lock that holds the ledger's `INSERT` and lets read-back
  pass, with a shortened client timeout, the ledger holds more than one charge for one key
  under `client`, and exactly one under `both`.
- AC10: fix `server` and `both`, a first attempt that ends by an error after the service
  committed: the run ends `run_complete` with one charge and one email, under one key.
- AC12: a known key with other arguments: every attempt fails with `IntentMismatch` for one
  key, no call is made, and the run ends `run_failed` at the restart limit.

**The workers.** The unchanged worker is `python -m eoa.runtime.worker`, as the supervisor
starts it. Where a test needs what that command cannot give, the worker is this file run as a
script (`child`, at the end): it runs the worker's own wiring, `worker.run_wired`, which
`worker.main` runs too, with one thing more, named by its flags: switches no fix value gives
(`--switches`),
a death at T1 through the decorator's `after_intent` hook or between the reply and the
intent's commit (`--die`), or a shorter client timeout (`--timeout`, the `timeout_s` argument
`ServiceClient` already has). The supervisor takes that command through its `argv` argument.
No production default changes, and nothing of it is reachable from a run of the matrix.

**What was sent.** With `dedup` on a second call writes no ledger row, so one row does not
show that one call was sent. AC2 and AC5 therefore give their workers a stand-in as the
payments service (`InFront`, through `EOA_PAYMENTS_URL`), which forwards every request to the
real service and notes it: the tests assert the calls and the read-backs the workers sent.
AC10 uses the same stand-in, set to answer a call with a 500 after the service performed it.

`make it` runs this module in the Compose stack's runner, `allinone it` beside the services and
the agent host. It skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` names
the Postgres database the services and the checkpointer use.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg"))

if HAVE_DEPS:
    import httpx
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row

    from eoa.effects import Effectful, Switches
    from eoa.effects.intents import INTENT_TABLE
    from eoa.effects.key import logical_step_key
    from eoa.runtime import supervisor, worker
    from eoa.runtime.client import AgentHostClient, agent_host_url
    from eoa.runtime.crashpoints import crash
    from eoa.services import contract, email, payments
    from eoa.services.client import TIMEOUT_S, ServiceClient
    from eoa.services.contract import IDEMPOTENCY_HEADER, RunConfig, Variants
    from eoa.services.ledger import Effect, args_hash
    from eoa.workloads import w1

DSN_ENV = "EOA_PG_DSN"
SRC = Path(__file__).resolve().parents[2] / "src"
WORKER_TIMEOUT_S = 60
RUN_BOUND_S = 120.0
CHARGE_ARGS = {"amount_cents": 1250}
# The client timeout of the workers of AC8, in place of `TIMEOUT_S` (10 s).
SHORT_TIMEOUT_S = 2.0
# How long AC8 waits to see the ledger's INSERTs held by its lock before it gives up.
HELD_WAIT_S = 45.0
# The point a `--die reply` worker reports: the reply arrived, the intent is not yet committed.
AFTER_REPLY = "after_reply"
# The switches no fix value gives (ADR 0007, Section 1, The decorator's switches).
SWITCHES = {
    "log+dedup": {"intent_log": True, "read_back": False, "server_dedup": True},
    "log": {"intent_log": True, "read_back": False, "server_dedup": False},
}
# The line a worker's log ends its traceback with, for the two errors that name their key.
ERROR_WITH_KEY = re.compile(r"^(?:[\w.]+\.)?(\w+): .*\bkey ([0-9a-f]{32})\b")


@pytest.fixture(scope="module")
def dsn() -> str:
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


# --- the workers ------------------------------------------------------------------------------


def worker_env(**overrides: str) -> dict[str, str]:
    path = os.environ.get("PYTHONPATH")
    python_path = os.pathsep.join([str(SRC)] + ([path] if path else []))
    return {**os.environ, "PYTHONPATH": python_path, **overrides}


def child_argv(config: RunConfig, attempt: int, *flags: str) -> list[str]:
    """The command of this file's worker (`child`), with its flags."""
    run = json.dumps(config.to_json())
    return [sys.executable, str(Path(__file__).resolve()), "child", *flags, run, str(attempt)]


def run_process(argv: list[str], **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=WORKER_TIMEOUT_S,
        check=False,
        env=worker_env(**env),
    )


def run_worker(config: RunConfig, attempt: int, **env: str) -> subprocess.CompletedProcess[str]:
    """The unchanged worker, as the supervisor starts it, with `env` added to its environment."""
    return run_process(supervisor.worker_argv(config, attempt), **env)


def run_child(
    config: RunConfig, attempt: int, *flags: str, **env: str
) -> subprocess.CompletedProcess[str]:
    return run_process(child_argv(config, attempt, *flags), **env)


def new_config(fix: str, durability: str, fault: str = "none") -> RunConfig:
    return RunConfig(
        run_id=f"rc-{fix}-{fault}-{durability}-{uuid.uuid4().hex[:10]}",
        durability=durability,
        fault=fault,
        fix=fix,
    )


def set_variants(run_id: str, variants: Mapping[str, Variants]) -> None:
    """Set each service's variants for the run, as the harness does before it starts it."""
    for name, wanted in variants.items():
        with ServiceClient(contract.service_url(name, os.environ)) as service:
            assert service.set_variants(run_id, wanted) == wanted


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


def intent_states(dsn: str, run_id: str) -> list[tuple[str, str]]:
    return [(row["idempotency_key"], row["state"]) for row in intent_rows(dsn, run_id)]


def leave_intended(dsn: str, run_id: str, args: Mapping[str, Any] = CHARGE_ARGS) -> str:
    """Write the intent of the run's `charge` call, as a worker that then died leaves it."""
    from eoa.runtime.postgres import open_intents

    key = keys_of(run_id)[0]
    with open_intents(dsn) as intents:
        _, written = intents.intend(key, run_id, payments.TOOL, args_hash(args))
    assert written
    return key


def last_json(text: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(text.strip().splitlines()[-1])
    return data


def died_at(process: subprocess.CompletedProcess[str], point: str) -> None:
    """The worker died by SIGKILL and reported `point` in `charge`, as at T2 to T6."""
    assert process.returncode == -signal.SIGKILL, (
        process.returncode,
        process.stdout,
        process.stderr,
    )
    assert last_json(process.stdout) == {"crashpoint": point, "node": "charge", "occurrence": 1}


def completed(process: subprocess.CompletedProcess[str], resume: str) -> dict[str, Any]:
    assert process.returncode == 0, process.stderr
    final = last_json(process.stdout)
    assert (final["resume"], final["done"]) == (resume, True), final
    return final


class InFront:
    """A stand-in in front of the payments service, which notes every request a worker sends.

    It forwards each `POST` (a call) with its body and its key, and each `GET` (read-back)
    with its query, to the real service, and notes the key and the status the service
    answered: `calls` for the calls, `reads` for the read-backs. It answers what the service
    answered; with `fails` it answers every call with HTTP 500 whatever the service said.

    A worker reaches it through `EOA_PAYMENTS_URL` (`through`). What it notes is what was
    sent, which the ledger cannot show with `dedup` on: there a second call writes no row.
    """

    def __init__(self, upstream: str, *, fails: bool = False) -> None:
        self.calls: list[tuple[str | None, int]] = []
        self.reads: list[tuple[str | None, int]] = []
        calls, reads = self.calls, self.reads
        target = upstream.rstrip("/")

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                key = self.headers.get(IDEMPOTENCY_HEADER)
                headers = {"Content-Type": "application/json"}
                if key is not None:
                    headers[IDEMPOTENCY_HEADER] = key
                reply = httpx.post(
                    target + self.path, content=body, headers=headers, timeout=TIMEOUT_S
                )
                calls.append((key, reply.status_code))
                if fails:
                    lost = b'{"detail": "the stand-in loses the reply of a committed call"}'
                    self.answer(500, lost)
                else:
                    self.answer(reply.status_code, reply.content)

            def do_GET(self) -> None:
                reply = httpx.get(target + self.path, timeout=TIMEOUT_S)
                asked = parse_qs(urlsplit(self.path).query).get("key", [None])
                reads.append((asked[0], reply.status_code))
                self.answer(reply.status_code, reply.content)

            def answer(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                """Write no access log: the test reads `calls` and `reads`."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever)

    def __enter__(self) -> InFront:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


@pytest.fixture
def in_front(dsn: str) -> Iterator[InFront]:
    with InFront(contract.service_url("payments", os.environ)) as stand_in:
        yield stand_in


def through(stand_in: InFront) -> dict[str, str]:
    """The environment that gives a worker the stand-in as its payments service."""
    return {"EOA_PAYMENTS_URL": stand_in.url}


def resume_after_kill(durability: str) -> str:
    """How attempt 1 enters the thread after a SIGKILL inside `charge` (ADR 0007, Section 3).

    Under `sync` the checkpoint `charge` starts from is saved before the node runs, so the
    worker resumes; under `exit` nothing is saved before the kill, so it submits the input.
    """
    return "resubmit" if durability == "exit" else "invoke_none"


# --- AC2: read-back finds the effect ----------------------------------------------------------


@pytest.mark.parametrize("durability", ["sync", "exit"])
@pytest.mark.parametrize("fix", ["client", "both"])
def test_ac2_an_effect_whose_intent_stayed_intended_is_read_back_and_not_called_again(
    dsn: str, in_front: InFront, fix: str, durability: str
) -> None:
    config = new_config(fix, durability)
    set_variants(config.run_id, config.service_variants())
    charge_key, notify_key = keys_of(config.run_id)
    # Attempt 0 dies between the reply and the intent's commit: the effect is in the ledger.
    died_at(run_child(config, 0, "--die", "reply", **through(in_front)), AFTER_REPLY)
    (charge,), sends = ledgers(dsn, config.run_id)
    assert sends == [] and charge.idempotency_key == charge_key
    assert intent_states(dsn, config.run_id) == [(charge_key, "intended")]
    assert (in_front.calls, in_front.reads) == ([(charge_key, 200)], [])
    # Attempt 1 is the unchanged worker: `charge` meets its intent and reconciles.
    final = completed(run_worker(config, 1, **through(in_front)), resume_after_kill(durability))
    charges, sends = ledgers(dsn, config.run_id)
    # With `dedup` off (`client`) every call writes a row: one row is no second call.
    assert charges == [charge] and len(sends) == 1
    # With `dedup` on (`both`) a second call would write no row. What the two workers sent to
    # the payments service says it: attempt 1 read back once and sent no call.
    assert (in_front.calls, in_front.reads) == ([(charge_key, 200)], [(charge_key, 200)])
    assert final["charge_id"] == charge.effect_id
    rows = intent_rows(dsn, config.run_id)
    assert [(row["idempotency_key"], row["state"]) for row in rows] == [
        (charge_key, "committed"),
        (notify_key, "committed"),
    ]
    # The intent holds the row read back, as it would hold the reply.
    assert Effect.from_json(rows[0]["result"]) == charge


# --- AC3: read-back off, server dedup on ------------------------------------------------------


@pytest.mark.parametrize("durability", ["sync", "exit"])
def test_ac3_without_read_back_the_call_is_sent_again_and_takes_the_stored_reply(
    dsn: str, durability: str
) -> None:
    # The services of a `server` run: `dedup` on and `readback` off. The decorator is given
    # an intent log with server dedup and without read-back, which no fix value gives.
    config = new_config("server", durability)
    variants = config.service_variants()
    assert variants["payments"] == Variants(dedup="on", readback="off")
    set_variants(config.run_id, variants)
    charge_key, notify_key = keys_of(config.run_id)
    died_at(run_child(config, 0, "--switches", "log+dedup", "--die", "reply"), AFTER_REPLY)
    (charge,), sends = ledgers(dsn, config.run_id)
    assert sends == [] and charge.idempotency_key == charge_key
    assert intent_states(dsn, config.run_id) == [(charge_key, "intended")]
    resumed = run_child(config, 1, "--switches", "log+dedup")
    final = completed(resumed, resume_after_kill(durability))
    # The service performed the key once: the resend got the first call's reply.
    charges, sends = ledgers(dsn, config.run_id)
    assert charges == [charge] and len(sends) == 1
    assert final["charge_id"] == charge.effect_id
    rows = intent_rows(dsn, config.run_id)
    assert [(row["idempotency_key"], row["state"]) for row in rows] == [
        (charge_key, "committed"),
        (notify_key, "committed"),
    ]
    assert Effect.from_json(rows[0]["result"]) == charge
    # Read-back is off at the service too: asked, it would have answered 404.
    with (
        ServiceClient(contract.service_url("payments", os.environ)) as service,
        pytest.raises(httpx.HTTPStatusError, match="404"),
    ):
        service.read_back(config.run_id, charge_key)


# --- the supervised runs of AC4, AC8, AC10 and AC12 -------------------------------------------


def supervise(
    config: RunConfig, tmp_path: Path, argv: supervisor.WorkerArgv = supervisor.worker_argv
) -> tuple[supervisor.Outcome, list[dict[str, Any]]]:
    """The run under the real supervisor, with `argv` as the command of each attempt."""
    events = supervisor.Events(tmp_path / "events.jsonl", config.run_id)
    outcome = supervisor.supervise(
        config, events, tmp_path / "logs", worker_env(), argv=argv, timeout_s=WORKER_TIMEOUT_S
    )
    return outcome, supervisor.read_events(events.path)


def attempt_log(tmp_path: Path, run_id: str, attempt: int) -> str:
    return (tmp_path / "logs" / f"{run_id}-{attempt}.log").read_text(encoding="utf-8")


def attempt_errors(tmp_path: Path, run_id: str, attempts: int) -> list[tuple[str, str]]:
    """The error each attempt ended by and the key it names, read from the attempt's log."""
    found: list[tuple[str, str]] = []
    for attempt in range(attempts):
        log = attempt_log(tmp_path, run_id, attempt)
        named = {
            (match.group(1), match.group(2))
            for line in log.splitlines()
            if (match := ERROR_WITH_KEY.match(line)) is not None
        }
        assert len(named) == 1, (attempt, named, log)
        found.extend(named)
    return found


def error_exits(events: list[dict[str, Any]]) -> list[int]:
    """The attempts that ended by an error: a `crash` with `exit` 1 and no signal or point."""
    crashes = [event for event in events if event["event"] == "crash"]
    for event in crashes:
        assert (event["exit"], event["signal"], event["point"]) == (1, None, None), event
    return [event["attempt"] for event in crashes]


def seconds_to_crash(events: list[dict[str, Any]], attempt: int) -> float:
    """From the attempt's `worker_start` to its `crash`, by the `ts` the supervisor wrote.

    `ts` is `datetime.now(UTC).isoformat()` (`supervisor.utc_now`): the wall clock, to the
    microsecond. `worker_start` is written once the worker's process has started and `crash`
    once it is reaped, so the difference holds everything the worker waited for.
    """
    at = {
        event["event"]: datetime.fromisoformat(event["ts"])
        for event in events
        if event["event"] in ("worker_start", "crash") and event["attempt"] == attempt
    }
    return (at["crash"] - at["worker_start"]).total_seconds()


def resumes(events: list[dict[str, Any]]) -> list[tuple[int, str]]:
    return [
        (event["attempt"], event["resume"]) for event in events if event["event"] == "worker_start"
    ]


def restart_limit(outcome: supervisor.Outcome, events: list[dict[str, Any]], run_id: str) -> None:
    """Four attempts, each ended by an error and each after the first resumed, then the limit."""
    assert outcome.to_json() == {"run_id": run_id, "status": "run_failed", "restarts": 3}
    assert error_exits(events) == [0, 1, 2, 3]
    assert (events[-1]["event"], events[-1]["reason"]) == ("run_failed", "restart limit")
    # Each failed worker left a checkpoint, under `exit` too, so each restart resumes the step.
    assert resumes(events) == [(0, "start"), *[(n, "invoke_none") for n in (1, 2, 3)]]


# --- AC4: neither read-back nor server dedup --------------------------------------------------


@pytest.mark.parametrize("durability", ["sync", "exit"])
def test_ac4_with_neither_every_attempt_is_unknown_for_one_key_and_no_call_is_made(
    dsn: str, tmp_path: Path, durability: str
) -> None:
    # The services at their defaults, and a decorator with an intent log alone.
    config = new_config("none", durability)
    charge_key = leave_intended(dsn, config.run_id)

    def argv(run: RunConfig, attempt: int) -> list[str]:
        return child_argv(run, attempt, "--switches", "log")

    outcome, events = supervise(config, tmp_path, argv)
    restart_limit(outcome, events, config.run_id)
    # The error and the key of every attempt: what tells this run from one that failed for
    # another reason, or before the step.
    assert attempt_errors(tmp_path, config.run_id, 4) == [("UnknownOutcome", charge_key)] * 4
    # With `dedup` off a call writes a row: none was made, in any attempt.
    assert ledgers(dsn, config.run_id) == ([], [])
    (row,) = intent_rows(dsn, config.run_id)
    assert (row["idempotency_key"], row["state"], row["result"]) == (charge_key, "intended", None)


# --- AC12: a known key with other arguments ---------------------------------------------------


@pytest.mark.parametrize("durability", ["sync", "exit"])
@pytest.mark.parametrize("fix", ["client", "both"])
def test_ac12_a_known_key_with_other_arguments_fails_every_attempt_and_makes_no_call(
    dsn: str, tmp_path: Path, fix: str, durability: str
) -> None:
    config = new_config(fix, durability)
    set_variants(config.run_id, config.service_variants())
    # The key of the run's `charge` is known, with the hash of another amount.
    charge_key = leave_intended(dsn, config.run_id, {"amount_cents": 999})
    outcome, events = supervise(config, tmp_path)
    restart_limit(outcome, events, config.run_id)
    assert attempt_errors(tmp_path, config.run_id, 4) == [("IntentMismatch", charge_key)] * 4
    for attempt in range(4):
        assert "another args_hash" in attempt_log(tmp_path, config.run_id, attempt)
    assert ledgers(dsn, config.run_id) == ([], [])
    (row,) = intent_rows(dsn, config.run_id)
    assert (row["idempotency_key"], row["state"], row["result"]) == (charge_key, "intended", None)
    assert row["args_hash"] == args_hash({"amount_cents": 999})


# --- AC5: T1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("durability", ["sync", "exit"])
@pytest.mark.parametrize("fix", ["client", "both"])
def test_ac5_a_worker_killed_at_t1_is_followed_by_one_call_and_one_ledger_row(
    dsn: str, in_front: InFront, fix: str, durability: str
) -> None:
    config = new_config(fix, durability)
    set_variants(config.run_id, config.service_variants())
    charge_key, notify_key = keys_of(config.run_id)
    # Attempt 0: the tools bound by the worker's own function, with `after_intent` set to die.
    died_at(run_child(config, 0, "--die", "t1", **through(in_front)), "T1")
    # What is durable at T1: the intent, and no effect. Nothing was sent.
    assert ledgers(dsn, config.run_id) == ([], [])
    (row,) = intent_rows(dsn, config.run_id)
    assert (row["idempotency_key"], row["state"], row["result"]) == (charge_key, "intended", None)
    assert (in_front.calls, in_front.reads) == ([], [])
    # Attempt 1 is the unchanged worker: read-back answers with no row, and the call is sent.
    final = completed(run_worker(config, 1, **through(in_front)), resume_after_kill(durability))
    # The tool was called once in the whole run, after one read-back. Under `both` the ledger
    # alone would not show it, since the service would answer a second call with no new row.
    assert (in_front.calls, in_front.reads) == ([(charge_key, 200)], [(charge_key, 200)])
    (charge,), (send,) = ledgers(dsn, config.run_id)
    assert (charge.idempotency_key, send.idempotency_key) == (charge_key, notify_key)
    assert (final["charge_id"], final["email_id"]) == (charge.effect_id, send.effect_id)
    rows = intent_rows(dsn, config.run_id)
    assert [(row["idempotency_key"], row["state"]) for row in rows] == [
        (charge_key, "committed"),
        (notify_key, "committed"),
    ]
    assert Effect.from_json(rows[0]["result"]) == charge


# --- AC6: T3 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("durability", ["exit", "async", "sync"])
@pytest.mark.parametrize("fix", ["client", "server", "both"])
def test_ac6_a_lost_reply_with_a_fix_leaves_one_charge_and_one_email(
    dsn: str, fix: str, durability: str
) -> None:
    config = new_config(fix, durability, "T3")
    variants = config.service_variants()
    assert variants["payments"].fault == "lost_reply"
    set_variants(config.run_id, variants)
    with AgentHostClient(agent_host_url(os.environ), timeout_s=RUN_BOUND_S) as host:
        reply = host.run(config)
        events = [json.loads(line) for line in host.events(config.run_id).splitlines()]
    # The lost reply is retried in its worker (`TOOL_RETRY`): no crash and no restart.
    assert reply == {"run_id": config.run_id, "status": "run_complete", "restarts": 0}, reply
    assert [event["event"] for event in events] == ["run_start", "worker_start", "run_complete"]
    charge_key, notify_key = keys_of(config.run_id)
    (charge,), (send,) = ledgers(dsn, config.run_id)
    # The retried call had the key of the call whose reply was lost.
    assert (charge.idempotency_key, send.idempotency_key) == (charge_key, notify_key)
    logged = [(charge_key, "committed"), (notify_key, "committed")]
    assert intent_states(dsn, config.run_id) == (logged if fix != "server" else [])


# --- AC10: an error exit after the service committed ------------------------------------------


@pytest.fixture
def commits_then_fails(dsn: str) -> Iterator[InFront]:
    """The call is performed, the reply is a 500: an ordinary error after the service committed.

    For the worker it is an error `TOOL_RETRY` does not retry.
    """
    with InFront(contract.service_url("payments", os.environ), fails=True) as stand_in:
        yield stand_in


@pytest.mark.parametrize("durability", ["sync", "exit"])
@pytest.mark.parametrize("fix", ["server", "both"])
def test_ac10_an_error_exit_after_the_service_committed_ends_with_one_charge_under_one_key(
    dsn: str, tmp_path: Path, commits_then_fails: InFront, fix: str, durability: str
) -> None:
    config = new_config(fix, durability)
    set_variants(config.run_id, config.service_variants())
    charge_key, notify_key = keys_of(config.run_id)

    def argv(run: RunConfig, attempt: int) -> list[str]:
        command = supervisor.worker_argv(run, attempt)
        # Attempt 0 is the worker itself, with the payments address of the stand-in.
        if attempt == 0:
            return ["env", f"EOA_PAYMENTS_URL={commits_then_fails.url}", *command]
        return command

    outcome, events = supervise(config, tmp_path, argv)
    assert outcome.to_json() == {"run_id": config.run_id, "status": "run_complete", "restarts": 1}
    assert error_exits(events) == [0]
    assert "HTTPStatusError" in attempt_log(tmp_path, config.run_id, 0)
    # The failed worker left a checkpoint, under `exit` too: the restart resumes `charge`.
    assert resumes(events) == [(0, "start"), (1, "invoke_none")]
    # The first execution sent its call once, and the service committed it.
    assert commits_then_fails.calls == [(charge_key, 200)]
    (charge,), (send,) = ledgers(dsn, config.run_id)
    # One charge, under the key of the first execution. With `dedup` on, a second execution
    # under another key would have written a second row.
    assert (charge.idempotency_key, send.idempotency_key) == (charge_key, notify_key)
    last = last_json(attempt_log(tmp_path, config.run_id, 1))
    assert (last["attempt"], last["resume"], last["done"]) == (1, "invoke_none", True), last
    assert (last["charge_id"], last["email_id"]) == (charge.effect_id, send.effect_id)
    rows = intent_rows(dsn, config.run_id)
    if fix == "server":
        assert rows == []
        return
    # `both`: the second execution met the intent of the first, under the same key.
    assert [(row["idempotency_key"], row["state"]) for row in rows] == [
        (charge_key, "committed"),
        (notify_key, "committed"),
    ]
    assert Effect.from_json(rows[0]["result"]) == charge


# --- AC8: the limit of `client` ---------------------------------------------------------------


def held_inserts(watch: psycopg.Connection[tuple[Any, ...]], wanted: int) -> set[int]:
    """The backends seen waiting for a lock on the payments ledger, until `wanted` were seen.

    An `INSERT` asks for the table's `ROW EXCLUSIVE` lock, which the test's `SHARE` lock
    holds: it shows in `pg_locks` as a lock on the relation that is not granted. It returns
    what it saw when `HELD_WAIT_S` is over, for the caller to judge.
    """
    table = contract.LEDGER_TABLES["payments"]
    seen: set[int] = set()
    deadline = time.monotonic() + HELD_WAIT_S
    while len(seen) < wanted and time.monotonic() < deadline:
        rows = watch.execute(
            "SELECT pid FROM pg_locks WHERE locktype = 'relation' AND NOT granted"
            " AND relation = %s::regclass",
            (table,),
        ).fetchall()
        seen.update(pid for (pid,) in rows)
        time.sleep(0.05)
    return seen


@pytest.mark.parametrize("durability", ["sync", "exit"])
@pytest.mark.parametrize("fix", ["client", "both"])
def test_ac8_a_request_in_flight_at_read_back_is_a_second_charge_under_client_and_not_both(
    dsn: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], fix: str, durability: str
) -> None:
    """The limit ADR 0007 states for `client` (Section 3), and that `both` closes it.

    The test's own session holds `LOCK TABLE payments_ledger IN SHARE MODE`: the service's
    `INSERT` waits and read-back's `SELECT` passes. Each worker's client gives up after
    `SHORT_TIMEOUT_S`, the worker exits by `httpx.ReadTimeout`, and the next attempt reconciles:
    read-back answers with no row and the call is sent again. The lock is released once a
    second `INSERT` was seen waiting, which is the resend.

    Under `client` the service has no `lock_timeout`: both requests then commit, two rows for
    one key. Under `both` the key's lock lets one request at a time reach the `INSERT`, so the
    resend waits for that lock while the first request waits for the table. A second `INSERT`
    can then be seen waiting only once the first transaction has ended, which it does after
    `DEDUP_WAIT_S`, by its `lock_timeout` on the table, with nothing committed (a 500 to a
    client that has given up). So under `both` the one row is never written by the request
    of attempt 0: it is written by the resend of a later attempt, attempt 1 unless its client
    times out as well, and an attempt after that one then reads the row back.
    """
    config = new_config(fix, durability)
    set_variants(config.run_id, config.service_variants())
    charge_key, notify_key = keys_of(config.run_id)
    lock = sql.SQL("LOCK TABLE {} IN SHARE MODE").format(
        sql.Identifier(contract.LEDGER_TABLES["payments"])
    )

    def argv(run: RunConfig, attempt: int) -> list[str]:
        return child_argv(run, attempt, "--timeout", str(SHORT_TIMEOUT_S))

    started = time.monotonic()
    with (
        psycopg.connect(dsn) as holder,
        psycopg.connect(dsn, autocommit=True) as watch,
        ThreadPoolExecutor(1) as pool,
    ):
        holder.execute(lock)
        try:
            run = pool.submit(supervise, config, tmp_path, argv)
            held = held_inserts(watch, 2)
        finally:
            # Released whatever was seen: no later test may find the ledger locked.
            holder.rollback()
        outcome, events = run.result(timeout=RUN_BOUND_S)
    seconds = time.monotonic() - started
    charges, sends = ledgers(dsn, config.run_id)
    # The record the PR carries: printed whatever the outcome.
    with capsys.disabled():
        print(
            f"\nclient limit ({fix}, {durability}): {len(charges)} charges, {outcome.status},"
            f" {outcome.restarts} restarts, {len(held)} INSERTs seen held, {seconds:.1f} s"
        )
    assert held, "the SHARE lock held no INSERT of the payments service: the lock did not block"
    assert len(held) >= 2, f"one INSERT was held and no resend was seen waiting: {held}"
    # Attempt 0 ended by the client's own timeout, and every failed attempt by an error.
    failed = error_exits(events)
    assert failed and failed[0] == 0, events
    assert "ReadTimeout" in attempt_log(tmp_path, config.run_id, 0)
    # The first mark of such a run (ADR 0007, Section 3, How such a run is recognised): a
    # `crash` with `exit` 1, `signal` null and `point` null (`error_exits`, above; `node` and
    # `occurrence` null with it), whose `ts` is at least the client's timeout after the `ts`
    # of the `worker_start` with the same `attempt`. The timeout here is `SHORT_TIMEOUT_S`.
    (crashed,) = [e for e in events if e["event"] == "crash" and e["attempt"] == 0]
    waited = seconds_to_crash(events, 0)
    with capsys.disabled():
        print(
            f"client limit ({fix}, {durability}): the crash of attempt 0 is {waited:.3f} s"
            f" after its worker_start, client timeout {SHORT_TIMEOUT_S} s"
        )
    if fix == "client":
        assert (crashed["node"], crashed["occurrence"]) == (None, None), crashed
        assert waited >= SHORT_TIMEOUT_S, (waited, events)
    assert outcome.status == "run_complete", (outcome, events)
    assert outcome.restarts == len(failed) <= supervisor.MAX_RESTARTS
    # Every attempt after the error exit resumed the step: one key in all of them.
    assert resumes(events) == [(0, "start"), *[(n + 1, "invoke_none") for n in failed]]
    assert {effect.idempotency_key for effect in charges} == {charge_key}
    assert [effect.idempotency_key for effect in sends] == [notify_key]
    if fix == "client":
        # More than one charge for the one key, and at most one per attempt of the run.
        assert 2 <= len(charges) <= 1 + supervisor.MAX_RESTARTS, charges
    else:
        assert len(charges) == 1, charges
    assert intent_states(dsn, config.run_id) == [
        (charge_key, "committed"),
        (notify_key, "committed"),
    ]


# --- the worker of the tests ------------------------------------------------------------------


class DiesAfterReply:
    """The payments client of a `--die reply` worker: the call is performed, then it dies.

    The death is between the service's reply and the intent's commit (ADR 0007, Section 2,
    transition 2): the effect is in the ledger and the intent stays `intended`.
    """

    def __init__(self, client: ServiceClient) -> None:
        self._client = client

    def call(self, run_id: str, args: Mapping[str, Any], key: str | None = None) -> Effect:
        effect = self._client.call(run_id, args, key)
        crash(AFTER_REPLY, "charge", 1)
        return effect

    def read_back(self, run_id: str, key: str) -> list[Effect]:
        return self._client.read_back(run_id, key)


def die_at_t1(key: str) -> None:
    """The `after_intent` hook of a `--die t1` worker (ADR 0007, Section 6, The test seam)."""
    crash("T1", "charge", 1)


def child(argv: Sequence[str]) -> int:
    """`test_reconcile.py child [flags] <run config JSON> <attempt>`: one attempt of the run.

    It is the worker's own wiring, `worker.run_wired`, which `worker.main` runs too: the two
    clients, the checkpointer, the intent log, the attempt, the printed summary and the exit
    status are the worker's. The flags give that wiring what they add (see the module
    docstring): how a client is opened (`--timeout`), an intent log the fix value does not
    turn on (`--switches`), and the binding of the tools. Without `--switches` the tools are
    bound by `worker.bind_tools`, as the run's fix value says.
    """
    parser = argparse.ArgumentParser(prog="test_reconcile.py child")
    parser.add_argument("--switches", choices=sorted(SWITCHES))
    parser.add_argument("--die", choices=["t1", "reply"])
    parser.add_argument("--timeout", type=float, default=TIMEOUT_S)
    parser.add_argument("config")
    parser.add_argument("attempt", type=int)
    args = parser.parse_args(argv)
    config = RunConfig.from_json(json.loads(args.config))
    after_intent = die_at_t1 if args.die == "t1" else None

    def connect(base_url: str) -> ServiceClient:
        return ServiceClient(base_url, args.timeout)

    def bind(
        run: RunConfig, charges: ServiceClient, sends: ServiceClient, intents: Any
    ) -> w1.Tools:
        target: Any = DiesAfterReply(charges) if args.die == "reply" else charges
        if args.switches is None:
            return worker.bind_tools(run, target, sends, intents, after_intent=after_intent)
        switches = Switches(**SWITCHES[args.switches])
        effectful = Effectful(switches, intents, after_intent=after_intent)
        return worker.keyed_tools(target, sends, effectful)

    return worker.run_wired(
        config,
        args.attempt,
        os.environ,
        connect=connect,
        # The switches a flag gives say whether intents are written, not the run's fix value.
        intent_log=SWITCHES[args.switches]["intent_log"] if args.switches else None,
        bind=bind,
    )


if __name__ == "__main__":
    if sys.argv[1:2] != ["child"]:
        sys.exit("usage: test_reconcile.py child [flags] <run config JSON> <attempt>")
    sys.exit(child(sys.argv[2:]))
