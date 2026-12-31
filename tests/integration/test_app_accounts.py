"""The application's accounts on Postgres, served by its process (ticket 5.3, #167; ADR 0012).

`python -m eoa.app` runs as a process of its own on the stack's Postgres, and the tests talk to
it over HTTP as a browser would. Its agent host is a stand-in (`AgentHost`), which answers for a
run what a test says: a 404, a connection that breaks, or the run's events. Its tables are read
and seeded with SQL where the confirmation's route would write them (a proposal, a run); that
route itself is tested in `test_app.py`.

- AC1 to AC3: consent, the stored password and the session, read back from the tables.
- AC4: another user's run is answered as one that does not exist.
- AC5: the deletion removes every row of the user's runs in the eight tables of the services,
  the intent log and the checkpointer, for a run of W1 with fix `both` that wrote in all of
  them, and touches no other user's; its refusals; and the run lock it takes.
- AC6: the output of the process, and Postgres's own log where the launcher keeps it readable,
  hold no username, password, token or address. The all-in-one launcher writes that log to
  `postgres.log` beside the cluster (`docker/allinone.sh`); under Compose it is the output of
  another container, which the runner cannot read, and that one test skips.
- AC7: the entrypoint's `postgres` role, run for real on a cluster of its own, asks for the
  password when it is given one and for none when it is not.

No test waits for the quiet period: a test sets the row's `ended_at`.

`make it` runs this module in the Compose stack's runner, `allinone it` beside the services and
the agent host. It skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` names
the Postgres database of the stack.
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg"))

if HAVE_DEPS:
    import httpx
    import psycopg
    from psycopg import sql

    from eoa.app import consent, postgres, runs, sessions
    from eoa.app.passwords import Hasher
    from eoa.app.postgres import PostgresStore
    from eoa.app.store import RUN_TABLES
    from eoa.model.scripted import ScriptedChatModel
    from eoa.runtime import worker
    from eoa.runtime.client import AgentHostClient, agent_host_url
    from eoa.services import contract, email, payments
    from eoa.services.client import ServiceClient
    from eoa.services.contract import RunConfig
    from eoa.workloads import w1

DSN_ENV = "EOA_PG_DSN"
ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
ENTRYPOINT = ROOT / "docker" / "entrypoint.sh"
# The trust cluster of the launchers asks for none: the application only refuses to start
# without a value (ADR 0012, Section 7).
UNASKED_PASSWORD = "a value the trust cluster does not ask for"
START_BOUND_S = 60.0
IN_FLIGHT = {"error": "run_in_flight"}
NOT_FOUND = {"error": "not_found"}
APP_TABLES = {
    "app_users": [
        "user_id",
        "username",
        "password_hash",
        "consent_version",
        "consented_at",
        "created_at",
    ],
    "app_sessions": ["token_hash", "user_id", "created_at", "expires_at"],
    "app_proposals": [
        "proposal_id",
        "user_id",
        "amount_cents",
        "recipient",
        "state",
        "created_at",
        "expires_at",
    ],
    "app_order_lines": [
        "proposal_id",
        "position",
        "product_id",
        "name",
        "price_cents",
        "quantity",
        "option_id",
        "option_name",
    ],
    "app_runs": [
        "run_id",
        "user_id",
        "proposal_id",
        "fix",
        "fault",
        "status",
        "restarts",
        "started_at",
        "ended_at",
    ],
    "app_shop_settings": ["user_id", "fix", "next_fault"],
}


@pytest.fixture(scope="module")
def dsn() -> str:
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
    return url


# --- the process, its stand-in agent host, its users ------------------------------------------


class AgentHost:
    """A stand-in for the agent host's `GET /runs/<run_id>/events`.

    A run with no reply set is one it never saw: 404. `DROP` closes the connection unanswered.
    """

    DROP = "drop"

    def __init__(self) -> None:
        replies: dict[str, str] = {}
        self.replies = replies

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                reply = replies.get(self.path.split("/")[2])
                if reply == AgentHost.DROP:
                    self.close_connection = True
                    return
                body = (reply or "").encode("utf-8")
                self.send_response(404 if reply is None else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def ended(self, run_id: str, status: str = "run_complete") -> None:
        self.replies[run_id] = (
            f'{{"ts": "t", "run_id": "{run_id}", "event": "run_start"}}\n'
            f'{{"ts": "t", "run_id": "{run_id}", "event": "{status}", "restarts": 0}}\n'
        )


@dataclass
class User:
    username: str
    password: str
    token: str = ""
    csrf: str = ""

    def headers(self) -> dict[str, str]:
        return {"Cookie": f"{sessions.COOKIE}={self.token}", sessions.CSRF_HEADER: self.csrf}


@dataclass
class App:
    """The served application, and every value its logs must not hold."""

    dsn: str
    base: str
    log: Path
    agent_host: AgentHost
    secrets: set[str] = field(default_factory=set)

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        user: User | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """One request on a connection of its own, with the session and the proof of `user`."""
        sent = {**({} if user is None else user.headers()), **(headers or {})}
        content = {} if method == "GET" else {"json": {} if body is None else body}
        return httpx.request(method, self.base + path, headers=sent, timeout=30, **content)

    def new_user(self) -> User:
        """A username and a password no other test uses; nothing is registered yet."""
        user = User(f"it-{uuid.uuid4().hex[:16]}", f"password {uuid.uuid4().hex}")
        self.secrets.update((user.username, user.password))
        return user

    def new_address(self) -> str:
        address = f"receipt.{uuid.uuid4().hex[:16]}@example.test"
        self.secrets.add(address)
        return address

    def register(self, user: User, version: str = consent.VERSION if HAVE_DEPS else "") -> Any:
        body = {
            "username": user.username,
            "password": user.password,
            "consent_version": version,
        }
        return self.request("POST", "/api/register", body)

    def login(self, user: User) -> httpx.Response:
        body = {"username": user.username, "password": user.password}
        reply = self.request("POST", "/api/login", body)
        if reply.status_code == 200:
            user.token = reply.cookies[sessions.COOKIE]
            user.csrf = reply.json()["csrf"]
            self.secrets.update((user.token, user.csrf))
        return reply

    def user(self) -> User:
        user = self.new_user()
        assert self.register(user).status_code == 201
        assert self.login(user).status_code == 200
        return user

    def delete(self, user: User) -> httpx.Response:
        return self.request("DELETE", "/api/account", {"password": user.password}, user)

    def output(self) -> str:
        return self.log.read_text(encoding="utf-8")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def app_env(dsn: str, port: int, agent_host: str) -> dict[str, str]:
    path = os.environ.get("PYTHONPATH")
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(SRC)] + ([path] if path else [])),
        "EOA_PG_DSN": dsn,
        "PGPASSWORD": UNASKED_PASSWORD,
        "EOA_APP_HOSTS": f"127.0.0.1:{port}",
        "EOA_APP_BIND_PORT": str(port),
        "EOA_AGENT_HOST_URL": agent_host,
    }


def wait_served(process: subprocess.Popen[bytes], base: str, log: Path) -> None:
    deadline = time.monotonic() + START_BOUND_S
    while time.monotonic() < deadline:
        assert process.poll() is None, log.read_text(encoding="utf-8")
        with contextlib.suppress(httpx.TransportError):
            if httpx.get(f"{base}/api/consent", timeout=5).status_code == 200:
                return
        time.sleep(0.1)
    raise AssertionError(f"the application did not start: {log.read_text(encoding='utf-8')}")


@pytest.fixture(scope="module")
def app(dsn: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[App]:
    """`python -m eoa.app` on the stack's Postgres, for the whole module."""
    agent_host = AgentHost()
    answering = threading.Thread(target=agent_host.server.serve_forever, daemon=True)
    answering.start()
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log = tmp_path_factory.mktemp("app") / "output.log"
    with log.open("wb") as output:
        process = subprocess.Popen(
            [sys.executable, "-m", "eoa.app"],
            stdout=output,
            stderr=subprocess.STDOUT,
            env=app_env(dsn, port, agent_host.url),
        )
        try:
            wait_served(process, base, log)
            yield App(dsn, base, log, agent_host)
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=15)
            agent_host.server.shutdown()
            agent_host.server.server_close()
            answering.join(timeout=10)


# --- what the tables hold ---------------------------------------------------------------------


def query(dsn: str, statement: Any, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cursor = conn.execute(statement, params)
        return cursor.fetchall() if cursor.description else []


def tables(dsn: str) -> list[str]:
    found = query(
        dsn,
        "SELECT table_name FROM information_schema.tables"
        " WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name",
    )
    return [str(name) for (name,) in found]


def tables_holding(dsn: str, value: str) -> dict[str, int]:
    """Every table of the database that holds `value` in a row, with how many rows do.

    Each row is searched as its text, and for the hexadecimal digits of `value` too: a `bytea`
    column, such as the checkpointer's blobs, is printed that way.
    """
    found = {}
    for table in tables(dsn):
        statement = sql.SQL(
            "SELECT count(*) FROM {} AS held"
            " WHERE strpos(held::text, %s::text) > 0 OR strpos(held::text, %s::text) > 0"
        ).format(sql.Identifier(table))
        ((count,),) = query(dsn, statement, (value, value.encode("utf-8").hex()))
        if count:
            found[table] = int(count)
    return found


def rows_of(dsn: str, run_id: str) -> dict[str, list[str]]:
    """The run's rows in each of the eight tables of `RUN_TABLES`, as text."""
    found = {}
    for table, column in RUN_TABLES:
        statement = sql.SQL(
            "SELECT held::text FROM {} AS held WHERE held.{} = %s ORDER BY 1"
        ).format(sql.Identifier(table), sql.Identifier(column))
        found[table] = [str(row) for (row,) in query(dsn, statement, (run_id,))]
    return found


def user_id_of(dsn: str, user: User) -> int:
    ((user_id,),) = query(
        dsn, "SELECT user_id FROM app_users WHERE username = %s", (user.username,)
    )
    return int(user_id)


def write_run(
    conn: psycopg.Connection[Any], user_id: int, address: str, status: str = "started"
) -> str:
    """The rows a confirmation writes: a confirmed proposal and its run."""
    proposal_id, run_id = secrets.token_hex(16), f"app-{secrets.token_hex(16)}"
    conn.execute(
        "INSERT INTO app_proposals"
        " (proposal_id, user_id, amount_cents, recipient, state, expires_at)"
        " VALUES (%s, %s, 1250, %s, 'confirmed', now() + interval '10 minutes')",
        (proposal_id, user_id, address),
    )
    conn.execute(
        "INSERT INTO app_runs (run_id, user_id, proposal_id, fix, fault, status)"
        " VALUES (%s, %s, %s, 'both', 'none', %s)",
        (run_id, user_id, proposal_id, status),
    )
    return run_id


def add_run(dsn: str, user: User, address: str, status: str = "started") -> str:
    user_id = user_id_of(dsn, user)
    with psycopg.connect(dsn, autocommit=True) as conn:
        return write_run(conn, user_id, address, status)


def add_line(dsn: str, order_id: str, name: str) -> None:
    query(
        dsn,
        "INSERT INTO app_order_lines (proposal_id, position, product_id, name, price_cents,"
        " quantity) VALUES (%s, 1, 'mug', %s, 1250, 1)",
        (order_id, name),
    )


def add_orders(dsn: str, user: User, run_id: str, address: str) -> list[str]:
    """Order lines for the run's proposal and for an order of the user that is not confirmed:
    the ids of both and the name that each line holds, which no other row does."""
    ((confirmed,),) = query(dsn, "SELECT proposal_id FROM app_runs WHERE run_id = %s", (run_id,))
    unconfirmed = secrets.token_hex(16)
    query(
        dsn,
        "INSERT INTO app_proposals"
        " (proposal_id, user_id, amount_cents, recipient, state, expires_at)"
        " VALUES (%s, %s, 1250, %s, 'proposed', now() + interval '10 minutes')",
        (unconfirmed, user_id_of(dsn, user), address),
    )
    names = [f"Mug {uuid.uuid4().hex}" for _ in range(2)]
    for order_id, name in zip((confirmed, unconfirmed), names, strict=True):
        add_line(dsn, order_id, name)
    return [str(confirmed), unconfirmed, *names]


def perform(dsn: str, run_id: str, address: str) -> None:
    """Run W1 for `address` with fix `both`, so the run has rows in all eight tables."""
    from langgraph.checkpoint.postgres import PostgresSaver

    from eoa.runtime.postgres import open_intents

    config = RunConfig(run_id=run_id, durability="sync", fault="none", fix="both")
    with (
        ServiceClient(contract.service_url("payments", os.environ)) as charging,
        ServiceClient(contract.service_url("email", os.environ)) as sending,
        PostgresSaver.from_conn_string(dsn) as saver,
        open_intents(dsn) as intents,
    ):
        variants = config.service_variants()
        charging.set_variants(run_id, variants["payments"])
        sending.set_variants(run_id, variants["email"])
        tools = worker.bind_tools(config, charging, sending, intents)
        model = ScriptedChatModel(script=w1.script(1250, address), seed=0)
        graph = w1.build(model, tools).compile(checkpointer=saver)
        final = graph.invoke(
            {"run_id": run_id, "amount_cents": 1250, "email": address},
            worker.thread_config(run_id),
            durability="sync",
        )
    assert final["done"] is True


def end(dsn: str, run_id: str, seconds_ago: int) -> None:
    """Set the run ended `seconds_ago`, so that no test waits for the quiet period."""
    query(
        dsn,
        "UPDATE app_runs SET status = 'run_complete', restarts = 0,"
        " ended_at = now() - make_interval(secs => %s::double precision) WHERE run_id = %s",
        (seconds_ago, run_id),
    )


# --- the tables, AC1 and AC2 --------------------------------------------------------------------


def test_the_application_creates_its_six_tables_with_the_adrs_columns(app: App) -> None:
    for table, columns in APP_TABLES.items():
        found = query(
            app.dsn,
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position",
            (table,),
        )
        assert [name for (name,) in found] == columns
    PostgresStore(app.dsn).ensure()  # a second start changes nothing


def test_ac1_nothing_is_stored_without_consent(app: App) -> None:
    user = app.new_user()
    for version in ("", "0", "1"):
        reply = app.register(user, version)
        assert (reply.status_code, reply.json()) == (422, {"error": "consent_required"})
    assert tables_holding(app.dsn, user.username) == {}
    assert tables_holding(app.dsn, user.password) == {}


def test_ac1_ac2_the_account_holds_its_consent_and_a_hash_and_no_plain_password(app: App) -> None:
    user = app.user()
    ((stored, version, fresh),) = query(
        app.dsn,
        "SELECT password_hash, consent_version, consented_at > now() - interval '5 minutes'"
        " FROM app_users WHERE username = %s",
        (user.username,),
    )
    assert (version, fresh) == (consent.VERSION, True)
    assert stored.startswith("scrypt$32768$8$1$")
    assert Hasher().verify(user.password, stored) is True
    assert tables_holding(app.dsn, user.username) == {"app_users": 1}
    assert tables_holding(app.dsn, user.password) == {}
    assert tables_holding(app.dsn, user.token) == {}


def test_ac2_a_wrong_password_and_an_unknown_username_get_one_answer(app: App) -> None:
    known = app.user()
    wrong = app.new_user()
    wrong.username = known.username
    replies = [app.login(wrong), app.login(app.new_user())]
    for reply in replies:
        assert (reply.status_code, reply.json()) == (401, {"error": "invalid_credentials"})
        assert "set-cookie" not in reply.headers


def test_a_taken_username_writes_no_row_and_raises_no_unique_violation(app: App) -> None:
    first = app.user()
    before = query(app.dsn, "SELECT * FROM app_users WHERE username = %s", (first.username,))
    second = app.new_user()
    second.username = first.username
    reply = app.register(second)
    assert (reply.status_code, reply.json()) == (409, {"error": "username_taken"})
    # The store's own call says so by its row count: a violation would raise here.
    assert PostgresStore(app.dsn).register(first.username, "a hash", consent.VERSION) is False
    after = query(app.dsn, "SELECT * FROM app_users WHERE username = %s", (first.username,))
    assert after == before
    assert "unhandled" not in app.output()


def test_of_registrations_of_one_name_at_once_one_is_accepted(app: App) -> None:
    user = app.new_user()
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda _: app.register(user).status_code, range(4)))
    assert sorted(replies) == [201, 409, 409, 409]
    assert tables_holding(app.dsn, user.username) == {"app_users": 1}


# --- the session and the guard, AC3 -------------------------------------------------------------


def test_ac3_the_session_is_stored_as_a_hash_expires_after_8_hours_and_ends_at_logout(
    app: App,
) -> None:
    user = app.user()
    stored = sessions.token_hash(user.token)
    held = "SELECT expires_at - created_at = interval '8 hours' FROM app_sessions"
    assert query(app.dsn, f"{held} WHERE token_hash = %s", (stored,)) == [(True,)]
    assert app.request("GET", "/api/session", user=user).json()["username"] == user.username
    assert app.request("POST", "/api/logout", user=user).status_code == 204
    assert query(app.dsn, f"{held} WHERE token_hash = %s", (stored,)) == []
    assert app.request("GET", "/api/session", user=user).status_code == 401


def test_ac3_an_expired_session_is_refused_and_the_next_login_deletes_it(app: App) -> None:
    user = app.user()
    stored = sessions.token_hash(user.token)
    query(
        app.dsn,
        "UPDATE app_sessions SET expires_at = now() WHERE token_hash = %s",
        (stored,),
    )
    assert app.request("GET", "/api/session", user=user).status_code == 401
    assert tables_holding(app.dsn, stored) == {"app_sessions": 1}
    assert app.login(user).status_code == 200
    assert tables_holding(app.dsn, stored) == {}


def test_ac3_a_state_changing_request_without_the_proof_is_refused(app: App) -> None:
    user = app.user()
    forgery = (403, {"error": "forgery_check_failed"})
    for headers in (
        {sessions.CSRF_HEADER: "0" * 64},
        {"Origin": "http://evil.example"},
        {"Content-Type": "text/plain"},
    ):
        reply = app.request("POST", "/api/logout", user=user, headers=headers)
        assert (reply.status_code, reply.json()) == forgery
    assert app.request("GET", "/api/session", user=user).status_code == 200


def test_a_host_outside_the_list_is_refused_and_get_health_is_not(app: App) -> None:
    other = {"Host": "evil.example"}
    refused = app.request("GET", "/api/consent", headers=other)
    assert (refused.status_code, refused.json()) == (400, {"error": "bad_host"})
    # What it answers is `tests/unit/app/`'s to pin: here only that it is not `bad_host`.
    assert app.request("GET", "/health", headers=other).status_code != 400


# --- ownership and the lookup, AC4 --------------------------------------------------------------


def test_ac4_no_route_shows_a_user_another_s_run(app: App) -> None:
    alice, bob = app.user(), app.user()
    run_id = add_run(app.dsn, alice, address := app.new_address())
    perform(app.dsn, run_id, address)
    end(app.dsn, run_id, 0)

    mine = app.request("GET", f"/api/runs/{run_id}", user=alice).json()
    assert (mine["status"], mine["amount_cents"], mine["recipient"]) == (
        "run_complete",
        1250,
        address,
    )
    assert [entry["tool"] for entry in mine["ledger"]] == ["payments.charge", "email.send"]
    listed = app.request("GET", "/api/runs", user=alice).json()["runs"]
    assert [run["run_id"] for run in listed] == [run_id]
    # Both name the run's proposal, by which the page finds a payment it had no answer for.
    ((proposal_id,),) = query(
        app.dsn, "SELECT proposal_id FROM app_runs WHERE run_id = %s", (run_id,)
    )
    assert mine["proposal_id"] == listed[0]["proposal_id"] == proposal_id

    other = app.request("GET", f"/api/runs/{run_id}", user=bob)
    never = app.request("GET", f"/api/runs/app-{'0' * 32}", user=bob)
    assert (other.status_code, other.json()) == (404, NOT_FOUND)
    assert (other.status_code, other.content) == (never.status_code, never.content)
    assert app.request("GET", "/api/runs", user=bob).json() == {"runs": []}
    # A NUL, which Postgres refuses in a value, is an unknown id as any other.
    assert app.request("GET", "/api/runs/app-%00", user=bob).status_code == 404
    # Bob acts on his own account only.
    assert app.delete(bob).status_code == 204
    assert app.request("GET", f"/api/runs/{run_id}", user=alice).json() == mine


def test_the_lookup_reads_the_end_of_a_run_from_the_real_agent_host(app: App) -> None:
    user = app.user()
    ran = add_run(app.dsn, user, app.new_address(), "interrupted")
    never_sent = add_run(app.dsn, user, app.new_address(), "interrupted")
    store = PostgresStore(app.dsn)
    url = agent_host_url(os.environ)
    config = RunConfig(run_id=ran, durability="sync", fault="none")
    with AgentHostClient(url) as client:
        assert client.run(config)["status"] == "run_complete"
    with AgentHostClient(url, timeout_s=runs.LOOKUP_TIMEOUT_S) as lookups:
        assert runs.look_up(store, lookups.events, ran) is True
        assert runs.look_up(store, lookups.events, never_sent) is False
        # The end is written once: a second lookup changes nothing.
        ended = store.run(user_id_of(app.dsn, user), ran)
        assert runs.look_up(store, lookups.events, ran) is False
    assert ended is not None and (ended.status, ended.restarts) == ("run_complete", 0)
    assert ended.ended_at is not None
    assert store.run(user_id_of(app.dsn, user), ran) == ended
    assert store.not_ended(user_id_of(app.dsn, user)) == [never_sent]


def test_ended_at_is_the_time_the_end_was_recorded_not_the_transaction_s_start(app: App) -> None:
    run_id = add_run(app.dsn, app.user(), app.new_address())
    with psycopg.connect(app.dsn) as conn:
        conn.execute("SELECT now()")
        conn.execute("SELECT pg_sleep(0.1)")
        conn.execute(postgres.END_RUN, ("run_failed", None, run_id))
        later = conn.execute(
            "SELECT ended_at > now() FROM app_runs WHERE run_id = %s", (run_id,)
        ).fetchone()
    assert later == (True,)


# --- the deletion, AC5 --------------------------------------------------------------------------


def test_ac5_the_deletion_leaves_no_trace_of_the_user_and_another_s_rows_whole(app: App) -> None:
    alice, bob = app.user(), app.user()
    addresses = {user.username: app.new_address() for user in (alice, bob)}
    run_ids, ordered = {}, {}
    for user in (alice, bob):
        address = addresses[user.username]
        run_ids[user.username] = run_id = add_run(app.dsn, user, address)
        # Order lines, those of an order that is not confirmed among them (#205, AC6).
        ordered[user.username] = add_orders(app.dsn, user, run_id, address)
        perform(app.dsn, run_id, address)
        end(app.dsn, run_id, 61)
        chosen = app.request("PATCH", "/api/operations/settings", {"fix": "none"}, user)
        assert chosen.status_code == 200
    gone, kept = run_ids[alice.username], run_ids[bob.username]
    # The settings' row names its user by the id alone (#207).
    ids = {user.username: user_id_of(app.dsn, user) for user in (alice, bob)}
    settings = "SELECT fix, next_fault FROM app_shop_settings WHERE user_id = %s"
    for user_id in ids.values():
        assert query(app.dsn, settings, (user_id,)) == [("none", "none")]

    # The search sees what is there: the run wrote in all eight tables, and the address is in
    # the proposal and, in the checkpointer's binary columns too, in the thread's checkpoints.
    assert all(rows_of(app.dsn, gone).values()), rows_of(app.dsn, gone).keys()
    assert {"app_proposals", "checkpoint_blobs", "checkpoint_writes"} <= set(
        tables_holding(app.dsn, addresses[alice.username])
    )
    for value in ordered[alice.username]:
        assert "app_order_lines" in tables_holding(app.dsn, value)
    whole = rows_of(app.dsn, kept)
    shown = app.request("GET", f"/api/runs/{kept}", user=bob).json()
    orders = app.request("GET", "/api/orders", user=bob).json()
    assert len(orders["orders"]) == 2

    reply = app.delete(alice)
    assert (reply.status_code, reply.content) == (204, b"")

    for value in (
        addresses[alice.username],
        alice.username,
        gone,
        sessions.token_hash(alice.token),
        *ordered[alice.username],
    ):
        assert tables_holding(app.dsn, value) == {}
    assert query(app.dsn, settings, (ids[alice.username],)) == []
    assert query(app.dsn, settings, (ids[bob.username],)) == [("none", "none")]
    assert app.request("GET", "/api/session", user=alice).status_code == 401
    assert rows_of(app.dsn, kept) == whole
    assert app.request("GET", f"/api/runs/{kept}", user=bob).json() == shown
    assert app.request("GET", "/api/orders", user=bob).json() == orders


@pytest.mark.parametrize("state", ["started", "interrupted"])
def test_ac5_the_deletion_waits_for_evidence_of_the_end_then_for_the_quiet_period(
    app: App, state: str
) -> None:
    user = app.user()
    run_id = add_run(app.dsn, user, address := app.new_address(), state)
    query(
        app.dsn,
        "UPDATE app_runs SET started_at = now() - interval '30 days' WHERE run_id = %s",
        (run_id,),
    )
    row = "SELECT status, ended_at IS NULL, ended_at <= now() FROM app_runs WHERE run_id = %s"

    # No evidence, however old the run: a 404, a connection that breaks, events without an end.
    start_only = f'{{"ts": "t", "run_id": "{run_id}", "event": "run_start"}}\n'
    for answer in (None, AgentHost.DROP, start_only):
        if answer is not None:
            app.agent_host.replies[run_id] = answer
        reply = app.delete(user)
        assert (reply.status_code, reply.json()) == (409, IN_FLIGHT)
        assert query(app.dsn, row, (run_id,)) == [(state, True, None)]

    # The end event is there: the lookup records it, and the quiet period begins.
    app.agent_host.ended(run_id)
    reply = app.delete(user)
    assert (reply.status_code, reply.json()) == (409, IN_FLIGHT)
    assert query(app.dsn, row, (run_id,)) == [("run_complete", False, True)]
    end(app.dsn, run_id, 45)
    assert app.delete(user).status_code == 409
    assert tables_holding(app.dsn, address) == {"app_proposals": 1}

    end(app.dsn, run_id, 61)
    assert app.delete(user).status_code == 204
    assert tables_holding(app.dsn, address) == {}


def test_ac5_a_deletion_that_fails_midway_deletes_nothing(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = app.user()
    run_id = add_run(app.dsn, user, address := app.new_address())
    perform(app.dsn, run_id, address)
    end(app.dsn, run_id, 61)
    before = rows_of(app.dsn, run_id)
    # The last statement of the transaction fails, after the rows of the eight tables.
    monkeypatch.setattr(postgres, "DELETE_USER", "SELECT 1 / (%s::bigint * 0)")
    with pytest.raises(psycopg.errors.DivisionByZero):
        PostgresStore(app.dsn).delete_account(user_id_of(app.dsn, user), 60.0)
    assert rows_of(app.dsn, run_id) == before
    assert app.request("GET", f"/api/runs/{run_id}", user=user).status_code == 200


def test_the_deletion_waits_for_the_run_lock_and_sees_the_run_its_holder_started(
    app: App,
) -> None:
    user_id = user_id_of(app.dsn, app.user())
    waiting = (
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        " AND classid = 20261226 AND objid = 1"
    )
    # The holder stands for a confirmation: it ends before the pool waits for the thread.
    with ThreadPoolExecutor(1) as pool, psycopg.connect(app.dsn) as holder:
        holder.execute(postgres.RUN_LOCK)
        run_id = write_run(holder, user_id, app.new_address())
        deletion = pool.submit(PostgresStore(app.dsn).delete_account, user_id, 60.0)
        deadline = time.monotonic() + 30
        while query(app.dsn, waiting) != [(1,)]:
            assert time.monotonic() < deadline, "the deletion did not wait for the run lock"
            assert not deletion.done(), "the deletion did not take the run lock"
            time.sleep(0.05)
        holder.commit()
        assert deletion.result(timeout=30) is False
    assert PostgresStore(app.dsn).not_ended(user_id) == [run_id]


def test_the_run_lock_is_not_the_bigint_lock_of_the_same_two_halves(app: App) -> None:
    """ADR 0012, Section 2, states the separate key spaces as recalled: this is the evidence."""
    halves = (20261226 << 32) | 1
    with psycopg.connect(app.dsn) as holder:
        holder.execute(postgres.RUN_LOCK)
        one = query(app.dsn, "SELECT pg_try_advisory_xact_lock(%s::bigint)", (halves,))
        two = query(app.dsn, "SELECT pg_try_advisory_xact_lock(20261226, 1)")
    assert (one, two) == ([(True,)], [(False,)])


# --- Postgres's authentication, AC7 -------------------------------------------------------------


@dataclass
class Cluster:
    """A Postgres of the entrypoint's `postgres` role, on a port of its own."""

    directory: Path
    port: int

    def dsn(self, host: str = "127.0.0.1") -> str:
        return f"host={host} port={self.port} user=postgres dbname=postgres connect_timeout=5"

    def ready(self) -> bool:
        """What the Compose healthcheck asks (`deploy/compose.yaml`): it gives no password."""
        command = ["pg_isready", f"--host={self.directory}", f"--port={self.port}"]
        options = ["--username=postgres", "--dbname=postgres"]
        asked = subprocess.run([*command, *options], capture_output=True, check=False)
        return asked.returncode == 0

    def methods(self) -> set[tuple[str, str]]:
        """Each rule of the running cluster as its connection type and its method."""
        rules = query(self.dsn(), "SELECT type, address, auth_method FROM pg_hba_file_rules")
        assert "samenet" in [address for _, address, _ in rules]
        return {(str(kind), str(method)) for kind, _, method in rules}


@contextlib.contextmanager
def role_postgres(password: str | None) -> Iterator[Cluster]:
    """The role, run as the image runs it, with `EOA_PG_PASSWORD` set to `password` if given."""
    # A short path: a socket's path has at most 107 characters.
    directory = Path(tempfile.mkdtemp(prefix="eoa-pg-"))
    cluster = Cluster(directory, free_port())
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("PG") and key != "EOA_PG_PASSWORD"
    }
    env.update(PGDATA=str(directory / "pgdata"), EOA_PG_SOCKET_DIR=str(directory))
    if password is not None:
        env["EOA_PG_PASSWORD"] = password
    log = directory / "server.log"
    try:
        with log.open("wb") as output:
            process = subprocess.Popen(
                ["bash", str(ENTRYPOINT), "postgres", "-c", f"port={cluster.port}"],
                stdout=output,
                stderr=subprocess.STDOUT,
                env=env,
            )
            try:
                deadline = time.monotonic() + START_BOUND_S
                while not cluster.ready():
                    printed = log.read_text(encoding="utf-8")
                    assert process.poll() is None, printed
                    assert time.monotonic() < deadline, printed
                    time.sleep(0.2)
                yield cluster
            finally:
                process.send_signal(signal.SIGINT)  # Postgres's fast shutdown
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=15)
        if password:
            assert password not in log.read_text(encoding="utf-8")
    finally:
        shutil.rmtree(directory)


def test_ac7_with_a_password_postgres_asks_every_connection_for_it(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    password = f"stack password {uuid.uuid4().hex}"
    with role_postgres(password) as cluster:
        for host in ("127.0.0.1", str(cluster.directory)):
            monkeypatch.delenv("PGPASSWORD", raising=False)
            with pytest.raises(psycopg.OperationalError, match="no password supplied"):
                psycopg.connect(cluster.dsn(host))
            monkeypatch.setenv("PGPASSWORD", "another password")
            with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
                psycopg.connect(cluster.dsn(host))
        # The clients get it from PGPASSWORD: the DSN never holds it.
        monkeypatch.setenv("PGPASSWORD", password)
        assert password not in cluster.dsn()
        assert cluster.methods() == {("local", "scram-sha-256"), ("host", "scram-sha-256")}
        store = PostgresStore(cluster.dsn())
        store.ensure()
        assert store.register("alice", "a hash", consent.VERSION) is True


def test_ac7_without_one_postgres_asks_for_none_as_in_the_experiment_s_stacks(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PGPASSWORD", raising=False)
    with role_postgres(None) as cluster:
        assert cluster.methods() == {("local", "trust"), ("host", "trust")}
    # And the stack these tests run on, the experiment's.
    assert query(dsn, "SELECT 1") == [(1,)]


# --- the logs, AC6: last, so that they are searched after every test above ----------------------


def exercise(app: App) -> None:
    """Every case whose log could hold a personal value, so the search stands on its own."""
    user = app.user()
    taken = app.new_user()
    taken.username = user.username
    assert app.register(taken).status_code == 409
    assert app.login(taken).status_code == 401
    run_id = add_run(app.dsn, user, address := app.new_address())
    app.agent_host.replies[run_id] = AgentHost.DROP
    assert app.request("GET", f"/api/runs/{run_id}?for={address}", user=user).status_code == 200
    assert app.request("GET", f"/api/runs/{address}", user=user).status_code == 404
    assert app.delete(user).status_code == 409
    end(app.dsn, run_id, 61)
    assert app.delete(user).status_code == 204


def test_ac6_the_output_of_the_process_holds_no_personal_value(app: App) -> None:
    exercise(app)
    output = app.output()
    for line in ("login: user", "delete: user", "is not shown ended (RemoteProtocolError)"):
        assert line in output, "the search is not of an empty output"
    assert "unhandled" not in output and "Traceback" not in output
    assert [value for value in app.secrets if value in output] == []


def test_ac6_postgres_s_own_log_holds_no_personal_value(app: App) -> None:
    exercise(app)
    ((data_directory,),) = query(app.dsn, "SHOW data_directory")
    log = Path(data_directory).parent / "postgres.log"
    if not log.is_file():
        pytest.skip("Postgres's log is another container's output here, not a file to read")
    # What the application avoids, done on purpose with a marker: the log is the right one, and
    # a unique violation does write the value it met.
    marker = f"marker-{uuid.uuid4().hex}"
    with psycopg.connect(app.dsn, autocommit=True) as conn:
        conn.execute("CREATE TEMPORARY TABLE marked (value TEXT UNIQUE)")
        conn.execute("INSERT INTO marked VALUES (%s)", (marker,))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("INSERT INTO marked VALUES (%s)", (marker,))
    written = log.read_text(encoding="utf-8", errors="replace")
    assert marker in written
    assert "app_users_username_key" not in written
    assert [value for value in app.secrets if value in written] == []
