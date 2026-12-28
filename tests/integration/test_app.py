"""The web application on the whole stack, with a stand-in for the model service (ticket 5.5,
#169; ADR 0012, Section 2 and Validation).

`python -m eoa.app` runs as a process of its own on the stack's Postgres, tool services and
agent host, and the tests talk to it over HTTP as the page does. The real adapter asks
`ModelService`, an HTTP server of this module that copies the amount and the address of the
request and counts what it was asked. No model runs here.

- AC1 and AC8: no ledger row before the confirmation, and exactly one run after it, also for 8
  confirmations at once, a restart between the confirmation and the send, and 4 runs in flight.
- AC2: the model is not called again across a restart of the application, and a run whose wait
  ended with the process is ended by the agent host's events alone.
- AC3: with a crash at T4, fix `none` shows 2 charges and 1 email, and `both` 1 and 1.
- AC10: a login, and a proposal, that race the deletion of their account.
- #190: each start sends the model one warm-up request, which writes no row and may fail.
- The memory of the process at rest and under 4 logins at once, printed as a warning so the
  job's log holds it (ADR 0012, Section 1, Hardening).

No test waits for a bound of the application. `make it` runs this module in the Compose stack's
runner, `allinone it` beside the services and the agent host. It skips unless `langgraph` and
`psycopg` are installed and `EOA_PG_DSN` names the Postgres database of the stack.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
import warnings
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg"))

if HAVE_DEPS:
    import httpx
    import psycopg

    from eoa.app import consent, postgres, sessions
    from eoa.app.postgres import PostgresStore
    from eoa.model import live, order, validate
    from eoa.runtime.client import AgentHostClient, agent_host_url
    from eoa.services import contract, email, payments
    from eoa.services.ledger import args_hash
    from eoa.workloads import w1

DSN_ENV = "EOA_PG_DSN"
SRC = Path(__file__).resolve().parents[2] / "src"
START_BOUND_S = 60.0
RUN_BOUND_S = 120.0
WEB_MEMORY_MIB = 384
BUSY = (503, {"error": "busy"})
NOT_CONFIRMABLE = (409, {"error": "not_confirmable"})
NOT_FOUND = (404, {"error": "not_found"})
CLEAR_RUNS = (
    "UPDATE app_runs SET status = 'run_failed', ended_at = now()"
    " WHERE status IN ('started', 'interrupted')"
)


def query(dsn: str, statement: Any, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cursor = conn.execute(statement, params)
        return cursor.fetchall() if cursor.description else []


@pytest.fixture(scope="module")
def dsn() -> str:
    return stack_dsn()


def stack_dsn() -> str:
    """The stack's Postgres with every table made; the test skips where there is no stack."""
    if not HAVE_DEPS:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    for service in contract.SERVICES:  # a missing address fails, it never skips
        contract.service_url(service, os.environ)
    from eoa.runtime.postgres import ensure_intent_table, setup

    setup(url)
    ensure_intent_table(url)
    payments.ensure_ledger(url)
    email.ensure_ledger(url)
    PostgresStore(url).ensure()
    return url


# --- the model service, the process, its users ------------------------------------------------


class ModelService:
    """A stand-in for llama.cpp's server: it copies what it finds and keeps what it was asked.

    A request for one token is the application's warm-up: it is kept apart from the users', and
    answered with the status `warm_up_status`.
    """

    def __init__(self) -> None:
        texts: list[str] = []
        warm_ups: list[dict[str, Any]] = []
        self.texts, self.warm_ups, self.warm_up_status = texts, warm_ups, 200
        service = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                status = 200 if self.path == validate.COMPLETIONS_PATH else 404
                if sent["max_tokens"] == 1:
                    warm_ups.append(sent)
                    status, body = service.warm_up_status, b"{}"
                else:
                    texts.append(sent["messages"][-1]["content"])
                    shop = sent["tools"][0]["function"]["name"] == "fill_basket"
                    body = json.dumps((filling if shop else copying)(texts[-1])).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


def copying(text: str) -> dict[str, Any]:
    """A reply that proposes the first amount in dollars and the first address of `text`."""
    amount = re.search(r"\d+(?:\.\d+)?", text)
    address = re.search(r"[\w.+-]+@[\w.-]+\w", text)
    assert amount is not None and address is not None
    arguments = {"amount": amount.group(), "unit": "dollars", "recipient": address.group()}
    return calling("propose_payment", arguments)


def filling(text: str) -> dict[str, Any]:
    """The assistant's reply with a line for each `<number> <product id>` of `text`."""
    lines = [{"id": name, "qty": int(n)} for n, name in re.findall(r"(\d+) ([a-z]+)", text)]
    return calling("fill_basket", {"lines": lines})


def calling(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    call = {"name": name, "arguments": json.dumps(arguments)}
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "c0", "type": "function", "function": call}],
    }
    return {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}]}


@dataclass
class User:
    username: str
    password: str
    token: str = ""
    csrf: str = ""

    def headers(self) -> dict[str, str]:
        return {"Cookie": f"{sessions.COOKIE}={self.token}", sessions.CSRF_HEADER: self.csrf}


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@dataclass
class App:
    """The served application, which a test can kill and start again on the same port, and
    every value its output must not hold."""

    dsn: str
    log: Path
    model: ModelService
    port: int = field(default_factory=free_port)
    process: subprocess.Popen[bytes] | None = None
    secrets: set[str] = field(default_factory=set)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        path = os.environ.get("PYTHONPATH")
        env = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(SRC)] + ([path] if path else [])),
            "EOA_PG_DSN": self.dsn,
            # The trust cluster of the launchers asks for none; the application needs a value.
            "PGPASSWORD": "a value the trust cluster does not ask for",
            "EOA_APP_HOSTS": f"127.0.0.1:{self.port}",
            "EOA_APP_BIND_PORT": str(self.port),
            "EOA_AGENT_HOST_URL": agent_host_url(os.environ),
            "EOA_LLM_URL": self.model.url,
        }
        with self.log.open("ab") as output:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "eoa.app"],
                stdout=output,
                stderr=subprocess.STDOUT,
                env=env,
            )
        deadline = time.monotonic() + START_BOUND_S
        while time.monotonic() < deadline:
            assert self.process.poll() is None, self.output()
            with contextlib.suppress(httpx.TransportError):
                if httpx.get(f"{self.base}/health", timeout=5).status_code == 200:
                    return
            time.sleep(0.1)
        raise AssertionError(f"the application did not start: {self.output()}")

    def stop(self, sent: signal.Signals = signal.SIGTERM) -> None:
        if self.process is None:
            return
        self.process.send_signal(sent)
        try:
            self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=15)
        self.process = None

    def output(self) -> str:
        return self.log.read_text(encoding="utf-8")

    def memory(self, name: str) -> float:
        """A figure of the process in MiB: `VmRSS`, what it holds now, or `VmHWM`, its peak."""
        assert self.process is not None
        status = Path(f"/proc/{self.process.pid}/status").read_text(encoding="utf-8")
        found = re.search(rf"^{name}:\s+(\d+) kB$", status, re.MULTILINE)
        assert found is not None
        return int(found.group(1)) / 1024

    def request(
        self, method: str, path: str, body: Any = None, user: User | None = None
    ) -> httpx.Response:
        """One request on a connection of its own, with the session and the proof of `user`."""
        content = {} if method == "GET" else {"json": {} if body is None else body}
        headers = {} if user is None else user.headers()
        return httpx.request(method, self.base + path, headers=headers, timeout=60, **content)

    def login(self, user: User) -> httpx.Response:
        body = {"username": user.username, "password": user.password}
        reply = self.request("POST", "/api/login", body)
        if reply.status_code == 200:
            user.token = reply.cookies[sessions.COOKIE]
            user.csrf = reply.json()["csrf"]
            self.secrets.update((user.token, user.csrf))
        return reply

    def user(self) -> User:
        user = User(f"it-{uuid.uuid4().hex[:16]}", f"password {uuid.uuid4().hex}")
        self.secrets.update((user.username, user.password))
        body = {"username": user.username, "password": user.password}
        version = {"consent_version": consent.VERSION}
        assert self.request("POST", "/api/register", {**body, **version}).status_code == 201
        assert self.login(user).status_code == 200
        return user

    def propose(self, user: User, amount: str = "43.21") -> dict[str, Any]:
        """A proposal of `user`, for an address no other test uses."""
        address = f"receipt.{uuid.uuid4().hex[:16]}@example.test"
        text = f"Charge {amount} dollars and send the receipt to {address}"
        self.secrets.update((address, text))
        reply = self.request("POST", "/api/proposals", {"text": text}, user)
        assert reply.status_code == 200, reply.text
        shown: dict[str, Any] = reply.json()
        assert shown["recipient"] == address
        return shown

    def confirm(self, user: User, proposal_id: str) -> httpx.Response:
        return self.request("POST", f"/api/proposals/{proposal_id}/confirm", user=user)

    def choose(self, user: User, **chosen: str) -> dict[str, str]:
        """Set the fix, the failure of the next order (`next_fault`), or both: the settings."""
        reply = self.request("PATCH", "/api/operations/settings", chosen, user)
        assert reply.status_code == 200, reply.text
        settings: dict[str, str] = reply.json()
        return settings

    def run(self, user: User, run_id: str) -> dict[str, Any]:
        """The run as the page reads it, once it has ended."""
        deadline = time.monotonic() + RUN_BOUND_S
        while time.monotonic() < deadline:
            reply = self.request("GET", f"/api/runs/{run_id}", user=user)
            assert reply.status_code == 200, reply.text
            shown: dict[str, Any] = reply.json()
            if shown["status"] in ("run_complete", "run_failed"):
                return shown
            time.sleep(0.2)
        raise AssertionError(f"the run did not end: {self.output()}")


@pytest.fixture(scope="module")
def app(dsn: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[App]:
    with serving(dsn, tmp_path_factory.mktemp("app") / "output.log") as served:
        yield served


@contextlib.contextmanager
def serving(dsn: str, log: Path) -> Iterator[App]:
    """The application on `dsn`, with a stand-in for the model service."""
    model = ModelService()
    answering = threading.Thread(target=model.server.serve_forever, daemon=True)
    answering.start()
    served = App(dsn, log, model)
    try:
        served.start()
        yield served
    finally:
        served.stop()
        model.server.shutdown()
        model.server.server_close()
        answering.join(timeout=10)


@pytest.fixture(autouse=True)
def no_run_in_flight(dsn: str) -> Iterator[None]:
    """The count of a confirmation is of every user's runs, so a test starts with none left by
    another, and leaves none."""
    query(dsn, CLEAR_RUNS)
    yield
    query(dsn, CLEAR_RUNS)


def rows(dsn: str, run_id: str) -> dict[str, int]:
    """How many rows the run has in each service's ledger, read from Postgres itself."""
    return {
        service: int(query(dsn, f"SELECT count(*) FROM {table} WHERE run_id = %s", (run_id,))[0][0])
        for service, table in contract.LEDGER_TABLES.items()
    }


def ledger_rows(dsn: str) -> int:
    tables = contract.LEDGER_TABLES.values()
    return sum(int(query(dsn, f"SELECT count(*) FROM {table}")[0][0]) for table in tables)


def runs_of(dsn: str, user: User) -> list[tuple[str, str]]:
    """The user's rows of `app_runs`: each run's id and its status."""
    statement = (
        "SELECT r.run_id, r.status FROM app_runs r JOIN app_users u ON u.user_id = r.user_id"
        " WHERE u.username = %s ORDER BY r.started_at"
    )
    found = query(dsn, statement, (user.username,))
    return [(str(run_id), str(status)) for run_id, status in found]


def state_of(dsn: str, proposal_id: str) -> str:
    ((state,),) = query(
        dsn, "SELECT state FROM app_proposals WHERE proposal_id = %s", (proposal_id,)
    )
    return str(state)


def user_id_of(dsn: str, user: User) -> int:
    ((user_id,),) = query(
        dsn, "SELECT user_id FROM app_users WHERE username = %s", (user.username,)
    )
    return int(user_id)


def hold_runs(dsn: str, user: User, count: int, status: str = "started") -> list[str]:
    """`count` runs of `user` that no agent host ever saw, as a confirmation writes them."""
    user_id, held = user_id_of(dsn, user), []
    for _ in range(count):
        proposal_id, run_id = secrets.token_hex(16), f"app-{secrets.token_hex(16)}"
        query(
            dsn,
            "INSERT INTO app_proposals"
            " (proposal_id, user_id, amount_cents, recipient, state, expires_at)"
            " VALUES (%s, %s, 1250, 'held@example.test', 'confirmed', now())",
            (proposal_id, user_id),
        )
        query(
            dsn,
            "INSERT INTO app_runs (run_id, user_id, proposal_id, fix, fault, status)"
            " VALUES (%s, %s, %s, 'both', 'none', %s)",
            (run_id, user_id, proposal_id, status),
        )
        held.append(run_id)
    return held


def never_sent(run_id: str) -> bool:
    """Whether the agent host answers 404 for the run: it never received it."""
    with AgentHostClient(agent_host_url(os.environ), timeout_s=10) as host:
        try:
            host.events(run_id)
        except httpx.HTTPStatusError as error:
            return error.response.status_code == 404
    return False


# --- AC1 and AC8: nothing before the confirmation, one run after it ------------------------------


def test_nothing_is_charged_before_the_confirmation_and_exactly_one_run_after(app: App) -> None:
    user = app.user()
    before = ledger_rows(app.dsn)
    shown = app.propose(user)
    assert shown["amount_cents"] == 4321
    assert runs_of(app.dsn, user) == []
    assert ledger_rows(app.dsn) == before
    assert state_of(app.dsn, shown["proposal_id"]) == "proposed"

    reply = app.confirm(user, shown["proposal_id"])
    assert reply.status_code == 202, reply.text
    run_id = reply.json()["run_id"]
    run = app.run(user, run_id)

    assert (run["status"], run["restarts"], run["fix"], run["fault"]) == (
        "run_complete",
        0,
        "both",
        "none",
    )
    assert [entry["tool"] for entry in run["ledger"]] == ["payments.charge", "email.send"]
    assert runs_of(app.dsn, user) == [(run_id, "run_complete")]
    assert ledger_rows(app.dsn) == before + 2
    # What was charged and sent is what was shown: the ledger keeps the hash of each call.
    charge, notify = w1.script(shown["amount_cents"], shown["recipient"])["plan", w1.PLAN_STEP]
    for service, call in (("payments", charge), ("email", notify)):
        table = contract.LEDGER_TABLES[service]
        ((held,),) = query(app.dsn, f"SELECT args_hash FROM {table} WHERE run_id = %s", (run_id,))
        assert held == args_hash(call.args)
    assert answer(app.confirm(user, shown["proposal_id"])) == NOT_CONFIRMABLE
    assert len(runs_of(app.dsn, user)) == 1


def answer(reply: httpx.Response) -> tuple[int, Any]:
    return reply.status_code, reply.json()


def test_of_8_confirmations_of_one_proposal_at_once_one_starts_a_run(app: App) -> None:
    user = app.user()
    proposal_id = app.propose(user)["proposal_id"]
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: app.confirm(user, proposal_id), range(8)))
    assert sorted(reply.status_code for reply in replies) == [202] + [409] * 7
    ((run_id, _),) = runs_of(app.dsn, user)
    assert app.run(user, run_id)["status"] == "run_complete"
    assert rows(app.dsn, run_id) == {"payments": 1, "email": 1}


def test_a_proposal_that_expired_or_is_another_user_s_starts_nothing(app: App) -> None:
    alice, bob = app.user(), app.user()
    proposal_id = app.propose(alice)["proposal_id"]
    assert answer(app.confirm(bob, proposal_id)) == NOT_FOUND
    expire = "UPDATE app_proposals SET expires_at = clock_timestamp() WHERE proposal_id = %s"
    query(app.dsn, expire, (proposal_id,))
    assert answer(app.confirm(alice, proposal_id)) == NOT_CONFIRMABLE
    assert runs_of(app.dsn, alice) == runs_of(app.dsn, bob) == []
    # The next proposal of the same user removes it: an unknown id from then on.
    app.propose(alice)
    assert answer(app.confirm(alice, proposal_id)) == NOT_FOUND


def waits_for_a_lock(dsn: str, of: Future[Any], statement: str) -> None:
    """Return once a connection of the database waits for a lock in `statement`."""
    waiting = (
        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND query LIKE %s"
    )
    deadline = time.monotonic() + 30
    while query(dsn, waiting, (f"{statement}%",)) == [(0,)]:
        assert not of.done(), f"it did not wait: {of.result()}"
        assert time.monotonic() < deadline, "nothing waited for the lock"
        time.sleep(0.02)


def test_a_proposal_that_expires_while_its_confirmation_waits_for_the_run_lock_is_refused(
    app: App,
) -> None:
    user = app.user()
    proposal_id = app.propose(user)["proposal_id"]
    expire = "UPDATE app_proposals SET expires_at = clock_timestamp() WHERE proposal_id = %s"
    with ThreadPoolExecutor(1) as pool, psycopg.connect(app.dsn) as holder:
        holder.execute(postgres.RUN_LOCK)
        confirming = pool.submit(app.confirm, user, proposal_id)
        waits_for_a_lock(app.dsn, confirming, postgres.RUN_LOCK)
        query(app.dsn, expire, (proposal_id,))
        holder.commit()
        assert answer(confirming.result(timeout=30)) == NOT_CONFIRMABLE
    assert runs_of(app.dsn, user) == []


def test_two_confirmations_at_once_with_3_runs_not_ended_start_one_run(app: App) -> None:
    alice, bob = app.user(), app.user()
    held = hold_runs(app.dsn, app.user(), 3, "interrupted")
    asked = [(user, app.propose(user)["proposal_id"]) for user in (alice, bob)]
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda each: app.confirm(*each), asked))
    assert sorted(reply.status_code for reply in replies) == [202, 503]
    refused = next(at for at, reply in enumerate(replies) if reply.status_code == 503)
    assert answer(replies[refused]) == BUSY
    assert state_of(app.dsn, asked[refused][1]) == "proposed"
    assert len(runs_of(app.dsn, alice) + runs_of(app.dsn, bob)) == 1
    # The run that started ends on evidence and frees its slot; the 3 others keep theirs.
    started = asked[1 - refused][0]
    app.run(started, replies[1 - refused].json()["run_id"])
    assert app.confirm(*asked[refused]).status_code == 202
    app.run(asked[refused][0], runs_of(app.dsn, asked[refused][0])[0][0])
    assert set(PostgresStore(app.dsn).not_ended()) == set(held)


def test_4_runs_written_before_the_application_started_make_a_confirmation_busy(app: App) -> None:
    """Also the restart between a confirmation and its send: a run whose row was committed and
    that was never sent is marked `interrupted` and is not sent by the new process."""
    owner, user = app.user(), app.user()
    app.stop(signal.SIGKILL)
    held = hold_runs(app.dsn, owner, 4)
    app.start()
    assert runs_of(app.dsn, owner) == [(run_id, "interrupted") for run_id in held]

    proposal_id = app.propose(user)["proposal_id"]
    assert answer(app.confirm(user, proposal_id)) == BUSY
    assert state_of(app.dsn, proposal_id) == "proposed"
    assert runs_of(app.dsn, user) == []
    # No evidence ends them: the agent host never saw them, and no one sends them.
    for run_id in held:
        assert never_sent(run_id)
        assert rows(app.dsn, run_id) == {"payments": 0, "email": 0}
    assert set(PostgresStore(app.dsn).not_ended()) == set(held)


# --- the warm-up of the model (#190, AC1 and AC2) ---------------------------------------------


@pytest.mark.parametrize(("status", "outcome"), [(200, "done"), (500, "model_error")])
def test_a_start_warms_the_model_up_once_and_writes_no_row(
    app: App, status: int, outcome: str
) -> None:
    def held() -> list[int]:
        own = ("users", "sessions", "proposals", "order_lines", "runs", "shop_settings")
        counts = [int(query(app.dsn, f"SELECT count(*) FROM app_{each}")[0][0]) for each in own]
        return [*counts, ledger_rows(app.dsn)]

    user = app.user()
    app.stop()
    before, asked, lines = held(), len(app.model.warm_ups), app.output().count("warm-up ")
    app.model.warm_up_status = status
    try:
        app.start()  # until `GET /health` answers 200
    finally:
        app.model.warm_up_status = 200
    assert app.model.warm_ups[asked:] == [
        {**order.request_body(live.WARM_UP_TEXT), "max_tokens": 1}
    ]
    assert held() == before
    assert app.output().count("warm-up ") == lines + 1
    assert f"warm-up {outcome} seconds=" in app.output()
    # The application serves as before, whatever became of the warm-up.
    assert app.propose(user)["amount_cents"] == 4321


# --- AC2: a restart of the application during a run -----------------------------------------------


def test_across_a_restart_the_model_is_not_called_again_and_the_run_is_ended_by_its_events(
    app: App,
) -> None:
    user = app.user()
    asked = len(app.model.texts)
    shown = app.propose(user)
    assert len(app.model.texts) == asked + 1
    app.choose(user, fix="both", next_fault="T4")
    run_id = app.confirm(user, shown["proposal_id"]).json()["run_id"]
    deadline = time.monotonic() + 30
    while never_sent(run_id):
        assert time.monotonic() < deadline, app.output()
        time.sleep(0.01)
    # The run is on the agent host; the wait for its answer dies with the application.
    app.stop(signal.SIGKILL)
    assert runs_of(app.dsn, user) == [(run_id, "started")]
    app.start()
    assert runs_of(app.dsn, user) == [(run_id, "interrupted")]

    # The session outlives the process, and reading the run ends it on the events.
    run = app.run(user, run_id)
    assert (run["status"], run["restarts"]) == ("run_complete", 1)
    assert rows(app.dsn, run_id) == {"payments": 1, "email": 1}
    assert answer(app.confirm(user, shown["proposal_id"])) == NOT_CONFIRMABLE
    assert runs_of(app.dsn, user) == [(run_id, "run_complete")]
    assert len(app.model.texts) == asked + 1
    assert f"lookup: run {run_id} ended, run_complete" in app.output()


# --- AC3: the demonstration ---------------------------------------------------------------------


@pytest.mark.parametrize(("fix", "charges"), [("none", 2), ("both", 1)])
def test_a_crash_at_t4_charges_twice_without_the_fix_and_once_with_it(
    app: App, fix: str, charges: int
) -> None:
    user = app.user()
    asked = len(app.model.texts)
    proposal_id = app.propose(user)["proposal_id"]
    app.choose(user, fix=fix, next_fault="T4")
    reply = app.confirm(user, proposal_id)
    assert reply.status_code == 202
    run = app.run(user, reply.json()["run_id"])
    assert (run["status"], run["restarts"], run["fix"], run["fault"]) == (
        "run_complete",
        1,
        fix,
        "T4",
    )
    tools = [entry["tool"] for entry in run["ledger"]]
    assert tools == ["payments.charge"] * charges + ["email.send"]
    assert rows(app.dsn, run["run_id"]) == {"payments": charges, "email": 1}
    # The crash and the restart of the worker did not ask the model again.
    assert len(app.model.texts) == asked + 1


# --- AC10: a login and a proposal that race the deletion of their account -------------------------

INVALID = (401, {"error": "invalid_credentials"})
LOCK_USER = "SELECT 1 FROM app_users WHERE user_id = %s FOR UPDATE"


def test_a_login_whose_account_is_deleted_while_it_waits_is_401(app: App) -> None:
    """The foreign key's case: the user's row is gone once the session can be inserted."""
    user = app.user()
    user_id = user_id_of(app.dsn, user)
    with ThreadPoolExecutor(1) as pool, psycopg.connect(app.dsn) as holder:
        holder.execute(postgres.DELETE_USER, (user_id,))
        login = pool.submit(app.login, user)
        waits_for_a_lock(app.dsn, login, "INSERT INTO app_sessions")
        holder.commit()
        assert answer(login.result(timeout=30)) == INVALID


def test_a_login_and_a_deletion_that_hold_each_other_s_rows_do_not_deadlock(app: App) -> None:
    """The deadlock's case: the login deletes the user's expired session, then needs the user's
    row, while the deletion holds that row and then needs the session's, by its cascade."""
    user = app.user()
    user_id = user_id_of(app.dsn, user)
    expired = "UPDATE app_sessions SET expires_at = now() - interval '1 hour' WHERE user_id = %s"
    query(app.dsn, expired, (user_id,))
    with ThreadPoolExecutor(1) as pool, psycopg.connect(app.dsn) as holder:
        holder.execute(LOCK_USER, (user_id,))
        login = pool.submit(app.login, user)
        waits_for_a_lock(app.dsn, login, "INSERT INTO app_sessions")
        holder.execute(postgres.DELETE_USER, (user_id,))
        holder.commit()
        assert answer(login.result(timeout=30)) == INVALID


def test_a_login_is_a_success_when_the_deletion_it_waited_for_is_undone(app: App) -> None:
    user = app.user()
    user_id = user_id_of(app.dsn, user)
    with ThreadPoolExecutor(1) as pool, psycopg.connect(app.dsn) as holder:
        holder.execute(postgres.DELETE_USER, (user_id,))
        login = pool.submit(app.login, user)
        waits_for_a_lock(app.dsn, login, "INSERT INTO app_sessions")
        holder.rollback()
        assert login.result(timeout=30).status_code == 200


def test_a_proposal_whose_account_is_deleted_while_it_waits_is_not_written(app: App) -> None:
    user = app.user()
    user_id = user_id_of(app.dsn, user)
    proposal = (user_id, secrets.token_hex(16), 1250, "gone@example.test", 600.0)
    with ThreadPoolExecutor(1) as pool, psycopg.connect(app.dsn) as holder:
        holder.execute(postgres.DELETE_USER, (user_id,))
        proposing = pool.submit(PostgresStore(app.dsn).propose, *proposal)
        waits_for_a_lock(app.dsn, proposing, "INSERT INTO app_proposals")
        holder.commit()
        assert proposing.result(timeout=30) is None


def test_logins_and_deletions_of_the_same_accounts_at_once_are_never_a_500(app: App) -> None:
    for _ in range(5):
        user = app.user()
        again = User(user.username, user.password)

        def delete(user: User = user) -> httpx.Response:
            return app.request("DELETE", "/api/account", {"password": user.password}, user)

        def login(user: User = again) -> httpx.Response:
            return app.login(User(user.username, user.password))

        asked: list[Callable[[], httpx.Response]] = [login, delete, login, login]
        with ThreadPoolExecutor(4) as pool:
            replies = [each.result(timeout=60) for each in [pool.submit(one) for one in asked]]
        statuses = [reply.status_code for reply in replies]
        assert statuses[1] == 204, statuses
        assert {statuses[0], statuses[2], statuses[3]} <= {200, 401}, statuses


# --- the process: its memory and its output -----------------------------------------------------


def test_the_process_stays_inside_its_memory_limit_under_4_logins_at_once(app: App) -> None:
    app.stop()
    app.start()
    rest = app.memory("VmRSS")
    users = [app.user() for _ in range(4)]
    for _ in range(3):
        with ThreadPoolExecutor(4) as pool:
            assert {reply.status_code for reply in pool.map(app.login, users)} == {200}
    peak = app.memory("VmHWM")
    warnings.warn(
        f"the web process: {rest:.0f} MiB at rest, {peak:.0f} MiB at its peak under 4 logins",
        stacklevel=1,
    )
    assert peak < WEB_MEMORY_MIB


def test_the_output_of_the_process_holds_no_value_of_a_user(app: App) -> None:
    """The last test of the module: every request of the tests above is in the output."""
    output = app.output()
    assert "confirm: user" in output and "propose: user" in output
    assert app.secrets
    found = [value for value in app.secrets if value in output]
    assert not found
    assert "Traceback" not in output and "unhandled" not in output
