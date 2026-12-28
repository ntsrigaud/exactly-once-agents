"""The operations data on the whole stack: the settings, the timeline and the comparison (ticket
5d.1, #207; ADR 0013, Sections 5 and 8).

`python -m eoa.app` runs as a process of its own on the stack's Postgres, tool services and
agent host, as in `test_app.py` and `test_app_orders.py`, whose helpers these tests use.

- AC1: the settings are the user's own, go with the account, and need today's consent.
- AC2: one choice of a failure reaches one order, also for confirmations at once, and a
  confirmation that fails midway uses nothing up.
- AC3 and AC4: the four rows of ADR 0013, Table 8, on the real services: charges 2, 1, 2 and 1,
  one receipt each, and the steps of the timeline in their order. `T3` runs under `sync`.
- AC5: a run the agent host does not know is told from the ledgers and its row, with a note.
- AC6: the comparison counts what the ledger holds, and leaves out a run that is not ended.
- AC7: another user's order is an unknown one, and no reply holds a key, a hash or an address.
- AC8: nothing of a user or an order is in the output of the process or in Postgres's log.
- A database of the version before, with its five tables, starts and keeps what it holds.

It skips where `test_app.py` does.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from test_app import (
    CLEAR_RUNS,
    HAVE_DEPS,
    NOT_FOUND,
    App,
    User,
    answer,
    query,
    rows,
    serving,
    stack_dsn,
    user_id_of,
    waits_for_a_lock,
)
from test_app_accounts import end, tables_holding
from test_app_orders import (
    DEFAULT_TOTAL,
    FORMS,
    TABLES_BEFORE,
    UNKNOWN,
    confirm,
    order,
    paid,
    read,
    written,
)

if HAVE_DEPS:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    from eoa.app import consent, postgres
    from eoa.app.passwords import Hasher
    from eoa.app.postgres import PostgresStore
    from eoa.runtime.client import AgentHostClient, agent_host_url

SETTINGS = "/api/operations/settings"
DEFAULT = {"fix": "both", "next_fault": "none"}
HELD = "SELECT fix, next_fault FROM app_shop_settings WHERE user_id = %s"
FAULTS_OF = "SELECT fault FROM app_runs WHERE user_id = %s ORDER BY fault"


@pytest.fixture(scope="module")
def dsn() -> str:
    return stack_dsn()


@pytest.fixture(scope="module")
def app(dsn: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[App]:
    with serving(dsn, tmp_path_factory.mktemp("operations") / "output.log") as served:
        yield served


@pytest.fixture(autouse=True)
def no_run_in_flight(dsn: str) -> Iterator[None]:
    """As in `test_app.py`: the count of a confirmation is of every user's runs."""
    query(dsn, CLEAR_RUNS)
    yield
    query(dsn, CLEAR_RUNS)


def settings(app: App, user: User) -> Any:
    reply = app.request("GET", SETTINGS, user=user)
    assert reply.status_code == 200, reply.text
    return reply.json()


def timeline(app: App, user: User, order_id: str) -> Any:
    return app.request("GET", f"/api/operations/orders/{order_id}/timeline", user=user)


def comparison(app: App, user: User) -> dict[str, Any]:
    reply = app.request("GET", "/api/operations/comparison", user=user)
    assert reply.status_code == 200, reply.text
    shown: dict[str, Any] = reply.json()
    return shown


def never_sent(app: App, user: User, order_id: str) -> str:
    """Confirm the order in the store alone: a run that no agent host ever saw."""
    run_id = f"app-{secrets.token_hex(16)}"
    PostgresStore(app.dsn).confirm(user_id_of(app.dsn, user), order_id, run_id, order=True)
    return run_id


# --- AC1: the settings are the user's own -----------------------------------------------------


def test_ac1_the_settings_are_stored_for_their_user_and_go_with_the_account(app: App) -> None:
    alice, bob = app.user(), app.user()
    alice_id, bob_id = (user_id_of(app.dsn, user) for user in (alice, bob))
    assert settings(app, alice) == DEFAULT
    assert query(app.dsn, HELD, (alice_id,)) == []
    # The first change writes the row; a field left out stays as it is.
    assert app.choose(alice, next_fault="T3") == {"fix": "both", "next_fault": "T3"}
    assert app.choose(alice, fix="none") == {"fix": "none", "next_fault": "T3"}
    assert settings(app, alice) == {"fix": "none", "next_fault": "T3"}
    assert query(app.dsn, HELD, (alice_id,)) == [("none", "T3")]
    assert settings(app, bob) == DEFAULT
    app.choose(bob, fix="none")

    for body, code in (
        ({"fix": "client", "next_fault": "none"}, "invalid_fix"),
        ({"fix": "both", "next_fault": "T5"}, "invalid_fault"),
        ({"fault": "T4"}, "invalid_request"),
    ):
        assert answer(app.request("PATCH", SETTINGS, body, alice)) == (422, {"error": code})
    assert query(app.dsn, HELD, (alice_id,)) == [("none", "T3")]

    password = {"password": alice.password}
    assert app.request("DELETE", "/api/account", password, alice).status_code == 204
    assert query(app.dsn, HELD, (alice_id,)) == []
    assert query(app.dsn, HELD, (bob_id,)) == [("none", "none")]


def test_ac1_an_account_of_an_earlier_consent_stores_no_setting(app: App) -> None:
    user = app.user()
    query(
        app.dsn,
        "UPDATE app_users SET consent_version = '1' WHERE username = %s",
        (user.username,),
    )
    refused = app.request("PATCH", SETTINGS, {"fix": "none"}, user)
    assert answer(refused) == (422, {"error": "consent_required"})
    assert settings(app, user) == DEFAULT
    assert query(app.dsn, HELD, (user_id_of(app.dsn, user),)) == []


def test_ac1_first_changes_at_once_keep_each_other(app: App) -> None:
    for _ in range(5):
        user_id, store = user_id_of(app.dsn, app.user()), PostgresStore(app.dsn)
        with ThreadPoolExecutor(2) as pool:
            fix = pool.submit(store.change_settings, user_id, "none", None)
            fault = pool.submit(store.change_settings, user_id, None, "T4")
            assert fix.result(timeout=30) and fault.result(timeout=30)
        assert query(app.dsn, HELD, (user_id,)) == [("none", "T4")]


def test_ac1_a_change_whose_account_is_deleted_while_it_waits_is_not_written(app: App) -> None:
    user_id = user_id_of(app.dsn, app.user())
    with ThreadPoolExecutor(1) as pool, psycopg.connect(app.dsn) as holder:
        holder.execute(postgres.DELETE_USER, (user_id,))
        changing = pool.submit(PostgresStore(app.dsn).change_settings, user_id, "none", "T4")
        waits_for_a_lock(app.dsn, changing, "INSERT INTO app_shop_settings")
        holder.commit()
        assert changing.result(timeout=30) is None
    assert query(app.dsn, HELD, (user_id,)) == []


# --- AC2: one choice reaches one order --------------------------------------------------------


def test_ac2_of_orders_confirmed_at_once_one_gets_the_failure_and_the_fix_stays(app: App) -> None:
    alice, bob = app.user(), app.user()
    order_ids = [order(app, alice)["order_id"] for _ in range(3)]
    app.choose(alice, fix="none", next_fault="T4")
    # Another user's order takes nothing of it, and nor does what a page sends.
    theirs = confirm(app, bob, order(app, bob)["order_id"], fix="none", fault="T4")
    assert theirs.status_code == 202
    assert settings(app, alice) == {"fix": "none", "next_fault": "T4"}
    with ThreadPoolExecutor(3) as pool:
        replies = list(pool.map(lambda each: confirm(app, alice, each), order_ids))
    assert [reply.status_code for reply in replies] == [202] * 3
    assert query(app.dsn, FAULTS_OF, (user_id_of(app.dsn, alice),)) == [
        ("T4",),
        ("none",),
        ("none",),
    ]
    given = "SELECT DISTINCT fix, fault FROM app_runs WHERE user_id = %s"
    assert query(app.dsn, given, (user_id_of(app.dsn, bob),)) == [("both", "none")]
    assert settings(app, alice) == {"fix": "none", "next_fault": "none"}
    for user, reply in ((bob, theirs), *((alice, each) for each in replies)):
        assert app.run(user, reply.json()["run_id"])["status"] == "run_complete"


def test_ac2_a_confirmation_that_fails_midway_changes_nothing(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = app.user()
    order_id = order(app, user)["order_id"]
    app.choose(user, fix="none", next_fault="T3")
    # The last statement of the transaction fails, after the run's row was written.
    monkeypatch.setattr(postgres, "USE_FAULT", "SELECT 1 / (%s::bigint * 0)")
    with pytest.raises(psycopg.errors.DivisionByZero):
        never_sent(app, user, order_id)
    assert settings(app, user) == {"fix": "none", "next_fault": "T3"}
    shown = read(app, user, order_id).json()
    assert (shown["state"], shown["run"]) == ("proposed", None)


def test_ac2_a_change_made_during_a_confirmation_is_for_the_next_order(app: App) -> None:
    """The confirmation holds the settings' row to its end: a choice made meanwhile waits, and
    is not set back with the one that is used up."""
    user = app.user()
    user_id = user_id_of(app.dsn, user)
    app.choose(user, next_fault="T4")
    with ThreadPoolExecutor(1) as pool, psycopg.connect(app.dsn) as holder:
        assert holder.execute(postgres.TAKE_SETTINGS, (user_id,)).fetchone() == ("both", "T4")
        changing = pool.submit(PostgresStore(app.dsn).change_settings, user_id, None, "T3")
        waits_for_a_lock(app.dsn, changing, "INSERT INTO app_shop_settings")
        holder.execute(postgres.USE_FAULT, (user_id,))
        holder.commit()
        changed = changing.result(timeout=30)
    assert changed is not None and changed.next_fault == "T3"
    assert settings(app, user) == {"fix": "both", "next_fault": "T3"}


@pytest.mark.parametrize("at_once", [1, 2])
def test_ac2_a_first_choice_made_during_a_confirmation_is_used_once_or_still_chosen(
    app: App, at_once: int
) -> None:
    """A user who never changed a setting has no row for the confirmation to lock. The holder has
    the user's row, so the confirmation stops at the insert of its run, after it read the
    settings; the first choice is committed there. With a second confirmation, which waits for
    the run lock meanwhile, that one gets the choice; without one, it is still chosen."""
    user = app.user()
    user_id = user_id_of(app.dsn, user)
    order_ids = [order(app, user)["order_id"] for _ in range(at_once)]
    assert query(app.dsn, HELD, (user_id,)) == []
    statements = ("INSERT INTO app_runs", postgres.RUN_LOCK)
    with ThreadPoolExecutor(at_once) as pool, psycopg.connect(app.dsn) as holder:
        holder.execute("SELECT 1 FROM app_users WHERE user_id = %s FOR UPDATE", (user_id,))
        confirming = []
        for order_id, statement in zip(order_ids, statements, strict=False):
            confirming.append(pool.submit(never_sent, app, user, order_id))
            waits_for_a_lock(app.dsn, confirming[-1], statement)
        change = (None, "T4", user_id, None, "T4")
        assert holder.execute(postgres.CHANGE_SETTINGS, change).fetchone() == ("both", "T4")
        holder.commit()
        run_ids = [each.result(timeout=30) for each in confirming]
    given = "SELECT fault FROM app_runs WHERE run_id = %s"
    faults = [query(app.dsn, given, (run_id,)) for run_id in run_ids]
    assert faults == [[("none",)], [("T4",)]][:at_once]
    left = "T4" if at_once == 1 else "none"
    assert settings(app, user) == {"fix": "both", "next_fault": left}


# --- AC3 and AC4: the four rows of Table 8 ----------------------------------------------------

STARTED, CHARGED = ("started", "run"), ("charged", "ledger")
AGAIN, RECEIPT = ("charged_again", "ledger"), ("receipt_sent", "ledger")
CRASHED, RESTARTED = ("crashed", "events"), ("restarted", "events")
LOST, COMPLETED = ("reply_lost", "choice"), ("completed", "events")
FOUND, KNOWN = ("payment_found", "choice"), ("result_known", "intent")
TABLE_8 = [
    (
        "T4",
        "none",
        2,
        1,
        [STARTED, CHARGED, CRASHED, RESTARTED, AGAIN, RECEIPT, COMPLETED],
    ),
    ("T4", "both", 1, 1, [STARTED, CHARGED, CRASHED, RESTARTED, KNOWN, RECEIPT, COMPLETED]),
    ("T3", "none", 2, 0, [STARTED, CHARGED, LOST, AGAIN, RECEIPT, COMPLETED]),
    ("T3", "both", 1, 0, [STARTED, CHARGED, LOST, FOUND, RECEIPT, COMPLETED]),
    ("none", "both", 1, 0, [STARTED, CHARGED, RECEIPT, COMPLETED]),
]
CONCLUDED = ("reply_lost", "result_known", "payment_found")


@pytest.mark.parametrize(("fault", "fix", "charges", "restarts", "steps"), TABLE_8)
def test_ac3_ac4_each_failure_ends_and_is_told_as_the_adr_s_table_says(
    app: App, fault: str, fix: str, charges: int, restarts: int, steps: list[tuple[str, str]]
) -> None:
    user = app.user()
    app.choose(user, fix=fix, next_fault=fault)
    made = order(app, user)
    order_id = made["order_id"]
    run_id = paid(app, user, order_id)
    assert rows(app.dsn, run_id) == {"payments": charges, "email": 1}
    with AgentHostClient(agent_host_url(os.environ), timeout_s=10) as host:
        start = json.loads(host.events(run_id).splitlines()[0])
    assert (start["event"], start["durability"]) == ("run_start", "sync")
    assert (start["fault"], start["fix"], start["occurrence"]) == (fault, fix, 1)

    reply = timeline(app, user, order_id)
    assert reply.status_code == 200, reply.text
    told = reply.json()
    assert list(told) == ["order_id", "status", "fix", "fault", "restarts", "steps", "notes"]
    assert (told["order_id"], told["status"]) == (order_id, "run_complete")
    assert (told["fix"], told["fault"], told["restarts"]) == (fix, fault, restarts)
    assert [(step["step"], step["source"]) for step in told["steps"]] == steps
    assert told["notes"] == []
    timed = [step for step in told["steps"] if step["step"] not in CONCLUDED]
    times = [datetime.fromisoformat(step["at"]) for step in timed]
    assert times == sorted(times)
    assert all(step["at"] is None for step in told["steps"] if step not in timed)
    # The times of the charges are the ledger's own.
    held = query(
        app.dsn,
        "SELECT committed_at FROM payments_ledger WHERE run_id = %s ORDER BY committed_at",
        (run_id,),
    )
    paid_at = [step["at"] for step in told["steps"] if step["step"].startswith("charged")]
    assert [datetime.fromisoformat(at) for at in paid_at] == [at for (at,) in held]

    # AC7: no key, no hash, no run id and no address, by the values Postgres holds for the run.
    kept = [run_id, made["recipient"]]
    for table in ("payments_ledger", "email_ledger", "effect_intents"):
        columns = "idempotency_key, args_hash"
        found = query(app.dsn, f"SELECT {columns} FROM {table} WHERE run_id = %s", (run_id,))
        kept += [str(value) for row in found for value in row if value is not None]
    assert len(kept) >= 4
    for body in (reply.text, app.request("GET", "/api/operations/comparison", user=user).text):
        assert [value for value in kept if value in body] == []
        assert "pid" not in body

    shown = comparison(app, user)
    assert (shown["orders"], shown["charges"], shown["not_ended"]) == (1, charges, 0)
    (row,) = shown["rows"]
    assert (row["as_expected"], row["over_cents"]) == (
        charges == 1,
        (charges - 1) * DEFAULT_TOTAL,
    )


# --- AC5: what is not known -------------------------------------------------------------------


def test_ac5_a_run_the_agent_host_does_not_know_is_told_from_its_row_with_a_note(app: App) -> None:
    user = app.user()
    order_id = order(app, user)["order_id"]
    unpaid = timeline(app, user, order_id).json()
    empty = {"status": None, "fix": None, "fault": None, "restarts": None}
    assert unpaid == {"order_id": order_id, **empty, "steps": [], "notes": []}

    run_id = never_sent(app, user, order_id)
    going = timeline(app, user, order_id).json()
    assert going["status"] == "started"
    assert [step["step"] for step in going["steps"]] == ["started"]
    assert [note["code"] for note in going["notes"]] == ["run_not_ended", "events_unavailable"]

    assert PostgresStore(app.dsn).end_run(run_id, "run_failed", None) is True
    failed = timeline(app, user, order_id).json()
    assert [(step["step"], step["source"]) for step in failed["steps"]] == [
        ("started", "run"),
        ("failed", "run"),
    ]
    assert [note["code"] for note in failed["notes"]] == ["events_unavailable"]


# --- AC6: the orders beside the charges -------------------------------------------------------


def test_ac6_the_comparison_names_the_order_charged_twice_and_no_other(app: App) -> None:
    alice, bob = app.user(), app.user()
    nothing = {"orders": 0, "charges": 0, "expected_cents": 0, "charged_cents": 0}
    assert comparison(app, alice) == {**nothing, "not_ended": 0, "rows": []}
    app.choose(alice, fix="none", next_fault="T3")
    twice = order(app, alice)["order_id"]
    paid(app, alice, twice)
    # Two orders for the same products are two payments, and no error.
    again = order(app, alice)["order_id"]
    paid(app, alice, again)
    going = order(app, alice, ("grinder", 1))["order_id"]
    never_sent(app, alice, going)
    order(app, alice)  # not confirmed
    paid(app, bob, order(app, bob, ("press", 1))["order_id"])

    shown = comparison(app, alice)
    assert {name: value for name, value in shown.items() if name != "rows"} == {
        "orders": 2,
        "charges": 3,
        "expected_cents": 2 * DEFAULT_TOTAL,
        "charged_cents": 3 * DEFAULT_TOTAL,
        "not_ended": 1,
    }
    given = ("order_id", "status", "fix", "fault", "total_cents", "charges", "over_cents")
    assert [tuple(row[name] for name in (*given, "as_expected")) for row in shown["rows"]] == [
        (twice, "run_complete", "none", "T3", DEFAULT_TOTAL, 2, DEFAULT_TOTAL, False),
        (again, "run_complete", "none", "none", DEFAULT_TOTAL, 1, 0, True),
        (going, "started", "none", "none", 4500, 0, None, None),
    ]
    assert [row["total_cents"] for row in comparison(app, bob)["rows"]] == [3200]


# --- AC7: the user's own orders ---------------------------------------------------------------


def test_ac7_another_user_s_timeline_is_unknown_and_every_route_needs_a_session(app: App) -> None:
    alice, bob = app.user(), app.user()
    order_id = order(app, alice)["order_id"]
    paid(app, alice, order_id)
    other, never = timeline(app, bob, order_id), timeline(app, bob, UNKNOWN)
    assert answer(other) == answer(never) == NOT_FOUND
    assert other.content == never.content
    assert timeline(app, bob, "%00").status_code == 404
    assert comparison(app, bob)["rows"] == []
    for method, path in (
        ("GET", SETTINGS),
        ("GET", "/api/operations/comparison"),
        ("GET", f"/api/operations/orders/{order_id}/timeline"),
    ):
        assert app.request(method, path).status_code == 401


# --- AC8: the logs ----------------------------------------------------------------------------

LINES = (
    *FORMS,
    r"events: run app-[0-9a-f]{32} has none to read \(\w+\)",
)
LINE = rf"\d{{4}}-\d\d-\d\d [\d:,]+ INFO eoa\.[a-z.]+ (?:{'|'.join(LINES)})"


def operating(app: App) -> list[str]:
    """An operator's way, from the settings to the deletion: the values no log may hold."""
    user = app.user()
    app.choose(user, fix="none", next_fault="T3")
    bad = {"fix": f"both {user.username}"}
    assert app.request("PATCH", SETTINGS, bad, user).status_code == 422
    made = order(app, user, ("travel", 7), ("press", 1))
    run_id = paid(app, user, made["order_id"])
    assert len(timeline(app, user, made["order_id"]).json()["steps"]) == 6
    assert timeline(app, user, made["recipient"]).status_code == 404
    lost = order(app, user)
    PostgresStore(app.dsn).end_run(never_sent(app, user, lost["order_id"]), "run_failed", None)
    assert timeline(app, user, lost["order_id"]).status_code == 200
    assert comparison(app, user)["orders"] == 2
    query(
        app.dsn,
        "UPDATE app_runs SET ended_at = now() - interval '61 seconds' WHERE user_id = %s",
        (user_id_of(app.dsn, user),),
    )
    end(app.dsn, run_id, 61)
    password = {"password": user.password}
    assert app.request("DELETE", "/api/account", password, user).status_code == 204
    values = [user.username, user.password]
    for each in (made, lost):
        values += [each["order_id"], each["recipient"], str(each["total_cents"])]
        values += [line["name"] for line in each["lines"]]
    return values


def test_ac8_the_output_of_the_process_holds_nothing_personal(app: App) -> None:
    values = operating(app)
    output = app.output()
    for done in ("settings: user", "events: run", "delete: user"):
        assert done in output, "the search is not of an empty output"
    assert [line for line in output.splitlines() if not re.fullmatch(LINE, line)] == []
    assert written([*values, *app.secrets], output) == []


def test_ac8_postgres_s_own_log_holds_nothing_personal(app: App) -> None:
    ((data_directory,),) = query(app.dsn, "SHOW data_directory")
    log = Path(data_directory).parent / "postgres.log"
    if not log.is_file():
        pytest.skip("Postgres's log is another container's output here, not a file to read")
    before = log.stat().st_size
    values = operating(app)
    # What the application avoids, done on purpose: the log is the right one, and it is not empty.
    with pytest.raises(psycopg.errors.UndefinedTable):
        query(app.dsn, "SELECT 1 FROM no_such_table_of_the_operations")
    lines = log.read_bytes()[before:].decode("utf-8", errors="replace").splitlines()
    assert any("no_such_table_of_the_operations" in line for line in lines)
    ours = [line for line in lines if "no_such_table_of_the_operations" not in line]
    kinds = re.compile(r"\b(?:ERROR|FATAL|PANIC|WARNING|DETAIL|CONTEXT|STATEMENT|PARAMETERS):")
    assert [line for line in ours if kinds.search(line)] == []
    texts = [line.partition("LOG:")[2] for line in ours if "LOG:  checkpoint" not in line]
    assert written(values, "\n".join(texts)) == []


# --- a database of the version before ---------------------------------------------------------

# The table Sprint 5c added to those of `TABLES_BEFORE`.
ORDER_LINES_BEFORE = (
    "CREATE TABLE app_order_lines ("
    " proposal_id TEXT NOT NULL REFERENCES app_proposals ON DELETE CASCADE,"
    " position INTEGER NOT NULL, product_id TEXT NOT NULL, name TEXT NOT NULL,"
    " price_cents INTEGER NOT NULL,"
    " quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 10),"
    " PRIMARY KEY (proposal_id, position))"
)


@pytest.fixture
def before(dsn: str) -> Iterator[tuple[str, User]]:
    """A database of its own with the five tables of the version before, and an account of it
    with one paid order, ended an hour ago."""
    name = sql.Identifier(f"eoa_before_{uuid.uuid4().hex[:12]}")
    query(dsn, sql.SQL("CREATE DATABASE {}").format(name))
    try:
        older = make_conninfo(dsn, dbname=name.as_string().strip('"'))
        for statement in (*TABLES_BEFORE, ORDER_LINES_BEFORE):
            query(older, statement)
        user = User(f"it-{uuid.uuid4().hex[:16]}", f"password {uuid.uuid4().hex}")
        query(
            older,
            "INSERT INTO app_users (username, password_hash, consent_version, consented_at)"
            " VALUES (%s, %s, %s, now())",
            (user.username, Hasher().hash(user.password), consent.VERSION),
        )
        query(
            older,
            "INSERT INTO app_proposals"
            " (proposal_id, user_id, amount_cents, recipient, state, expires_at)"
            " SELECT %s, user_id, 1200, 'old@example.test', 'confirmed', now() FROM app_users",
            (UNKNOWN,),
        )
        query(
            older,
            "INSERT INTO app_order_lines VALUES (%s, 1, 'mug', 'An Older Mug', 1200, 1)",
            (UNKNOWN,),
        )
        query(
            older,
            "INSERT INTO app_runs"
            " (run_id, user_id, proposal_id, fix, fault, status, restarts, started_at, ended_at)"
            " SELECT 'app-before', user_id, %s, 'none', 'T4', 'run_complete', 1,"
            " now() - interval '61 minutes', now() - interval '1 hour' FROM app_users",
            (UNKNOWN,),
        )
        yield older, user
    finally:
        query(dsn, sql.SQL("DROP DATABASE {} WITH (FORCE)").format(name))


def test_a_database_of_the_version_before_starts_and_keeps_its_accounts_and_orders(
    before: tuple[str, User], tmp_path: Path
) -> None:
    older, alice = before
    with serving(older, tmp_path / "output.log") as app:
        assert app.login(alice).status_code == 200
        (kept,) = app.request("GET", "/api/orders", user=alice).json()["orders"]
        assert (kept["order_id"], kept["total_cents"]) == (UNKNOWN, 1200)
        assert [line["name"] for line in kept["lines"]] == ["An Older Mug"]
        assert settings(app, alice) == DEFAULT
        # No tool service and no agent host ever wrote for this database.
        told = timeline(app, alice, UNKNOWN).json()
        assert [step["step"] for step in told["steps"]] == ["started", "completed"]
        assert (told["fix"], told["fault"], told["restarts"]) == ("none", "T4", 1)
        assert [note["code"] for note in told["notes"]] == ["events_unavailable"]
        (row,) = comparison(app, alice)["rows"]
        assert (row["charges"], row["over_cents"], row["as_expected"]) == (0, -1200, False)

        assert app.choose(alice, next_fault="T4") == {"fix": "both", "next_fault": "T4"}
        password = {"password": alice.password}
        assert app.request("DELETE", "/api/account", password, alice).status_code == 204
        assert query(older, "SELECT count(*) FROM app_shop_settings") == [(0,)]
        assert tables_holding(older, alice.username) == {}
