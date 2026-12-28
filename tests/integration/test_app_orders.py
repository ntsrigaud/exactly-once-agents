"""The shop on the whole stack: orders, their runs, the statement (ticket 5c.3, #205; ADR 0013).

`python -m eoa.app` runs as a process of its own on the stack's Postgres, tool services and
agent host, as in `test_app.py`, whose application and stand-in for the model service these tests
use.

- AC1: the assistant's lines come from the catalogue, and no table holds the text.
- AC2: an order and its lines are one transaction at the catalogue's prices.
- AC3: one run with the order's total and address, also for 8 confirmations at once.
- AC4: another user's order is an unknown one on every route that names an order.
- AC5: an order charged twice, by a crash at T4 without the fix, has two statement lines.
- AC6: no table holds a trace of a deleted account's orders, and an expired order takes its lines.
- AC7: a database of the version before starts, keeps its accounts, and stores nothing new for them.
- Ticket 6c.1 (#241): the milk of a drink is stored with its line, and a database made by v0.3.0
  is read as before.
- Ticket 6c.2 (#242): a wish and a follow-up are answered from the menu and stored nowhere.
- AC9: a customer's way from the registration to the deletion leaves no value in the output of
  the process nor in Postgres's own log, which is read where `test_app_accounts.py` reads it; and
  Postgres is set to log no statement and no parameter, on every launcher.

It skips where `test_app.py` does.
"""

from __future__ import annotations

import re
import secrets
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from test_app import (
    CLEAR_RUNS,
    HAVE_DEPS,
    LOCK_USER,
    NOT_CONFIRMABLE,
    NOT_FOUND,
    App,
    User,
    answer,
    query,
    rows,
    runs_of,
    serving,
    stack_dsn,
    user_id_of,
    waits_for_a_lock,
)
from test_app_accounts import end, tables_holding

if HAVE_DEPS:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    from eoa.app import postgres
    from eoa.app.passwords import Hasher
    from eoa.app.postgres import PostgresStore
    from eoa.app.store import ConfirmRefusedError, OrderLine
    from eoa.services import contract
    from eoa.services.ledger import args_hash
    from eoa.workloads import w1

UNKNOWN = "0" * 32
LINES_HELD = (
    "SELECT position, product_id, name, price_cents, quantity FROM app_order_lines"
    " WHERE proposal_id = %s ORDER BY position"
)
PROPOSALS_OF = "SELECT count(*) FROM app_proposals WHERE user_id = %s"


@pytest.fixture(scope="module")
def dsn() -> str:
    return stack_dsn()


@pytest.fixture(scope="module")
def app(dsn: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[App]:
    with serving(dsn, tmp_path_factory.mktemp("shop") / "output.log") as served:
        yield served


@pytest.fixture(autouse=True)
def no_run_in_flight(dsn: str) -> Iterator[None]:
    """As in `test_app.py`: the count of a confirmation is of every user's runs."""
    query(dsn, CLEAR_RUNS)
    yield
    query(dsn, CLEAR_RUNS)


def new_address(app: App) -> str:
    address = f"receipt.{uuid.uuid4().hex[:16]}@example.test"
    app.secrets.add(address)
    return address


def order(app: App, user: User, *lines: tuple[str, int], **more: Any) -> dict[str, Any]:
    """A new order of `user`, for an address no other test uses."""
    given = [{"product_id": name, "quantity": n, "price_cents": 1} for name, n in lines]
    body = {"lines": given or DEFAULT, "recipient": new_address(app), "total_cents": 1, **more}
    reply = app.request("POST", "/api/orders", body, user)
    assert reply.status_code == 201, reply.text
    shown: dict[str, Any] = reply.json()
    return shown


DEFAULT = [{"product_id": "dark", "quantity": 2}, {"product_id": "mug", "quantity": 1}]
DEFAULT_TOTAL = 4100


def read(app: App, user: User, order_id: str) -> Any:
    return app.request("GET", f"/api/orders/{order_id}", user=user)


def confirm(app: App, user: User, order_id: str, **sent: str) -> Any:
    """Confirm the order; what is `sent` is not read (#207)."""
    return app.request("POST", f"/api/orders/{order_id}/confirm", sent, user)


def paid(app: App, user: User, order_id: str) -> str:
    """Confirm the order and wait for its run's end: the run's id."""
    reply = confirm(app, user, order_id)
    assert reply.status_code == 202, reply.text
    run_id: str = reply.json()["run_id"]
    assert app.run(user, run_id)["status"] == "run_complete"
    return run_id


def statement(app: App, user: User) -> dict[str, Any]:
    reply = app.request("GET", "/api/statement", user=user)
    assert reply.status_code == 200, reply.text
    shown: dict[str, Any] = reply.json()
    return shown


def expire(dsn: str, order_id: str) -> None:
    query(
        dsn,
        "UPDATE app_proposals SET expires_at = clock_timestamp() WHERE proposal_id = %s",
        (order_id,),
    )


def without_lines(dsn: str, order_id: str) -> str:
    """Make the order the proposal of a typed payment, as a start before the shop left it."""
    query(dsn, "DELETE FROM app_order_lines WHERE proposal_id = %s", (order_id,))
    return order_id


# --- AC1 and AC2: the assistant, and an order with its lines ----------------------------------


def test_ac1_the_assistant_answers_from_the_catalogue_and_no_table_holds_the_text(app: App) -> None:
    user, marker = app.user(), f"gift for {uuid.uuid4().hex}"
    reply = app.request("POST", "/api/assistant", {"text": f"2 dark, {marker}"}, user)
    (line,) = reply.json()["lines"]
    assert (line["product_id"], line["quantity"], line["line_cents"]) == ("dark", 2, 2900)
    assert tables_holding(app.dsn, marker) == {}
    assert query(app.dsn, PROPOSALS_OF, (user_id_of(app.dsn, user),)) == [(0,)]


def test_a_wish_gets_products_of_the_menu_and_nothing_is_stored(app: App) -> None:
    """Ticket 6c.2 (#242), AC1, AC3: the wish of an earlier reply, which needs no model."""
    user, asked = app.user(), len(app.model.texts)
    wished = {"wish": {"served": "hot", "max_cents": 500}}
    reply = app.request("POST", "/api/assistant", wished, user)
    assert reply.status_code == 200, reply.text
    shown = reply.json()
    assert set(shown) == {"wish", "marks", "products", "more", "left_out"}
    assert [each["product_id"] for each in shown["products"]] == ["flat", "shot", "siesta"]
    assert (shown["more"], shown["left_out"]) == (2, None)
    # Nothing on the menu is all of it: the wish that was left out is named.
    pastry = {"wish": {"group": "bakery", "served": "hot"}}
    assert app.request("POST", "/api/assistant", pastry, user).json()["left_out"] == "served"
    assert len(app.model.texts) == asked
    assert query(app.dsn, PROPOSALS_OF, (user_id_of(app.dsn, user),)) == [(0,)]


def test_a_follow_up_gives_lines_with_a_milk_and_no_table_holds_the_conversation(app: App) -> None:
    """Ticket 6c.2 (#242), AC4."""
    # One word of letters, since a digit in it could be read as a quantity.
    user, marker = app.user(), "".join(chr(ord("a") + int(each, 16)) for each in uuid.uuid4().hex)
    body = {"text": f"2 flat white and 1 mint tea, {marker}", "shown": ["flat", "mint"]}
    reply = app.request("POST", "/api/assistant", body, user)
    lines = [
        (line["product_id"], line["option_id"], line["quantity"], line["marks"], line["others"])
        for line in reply.json()["lines"]
    ]
    assert lines == [("flat", "whole", 2, [], []), ("mint", None, 1, [], [])]
    assert app.model.texts[-1] == (
        f"The customer was just shown: 1. flat, 2. mint.\nThe customer typed: {body['text']}"
    )
    assert tables_holding(app.dsn, marker) == {}
    assert query(app.dsn, PROPOSALS_OF, (user_id_of(app.dsn, user),)) == [(0,)]


def test_ac2_an_order_is_stored_with_its_lines_at_the_catalogue_s_prices(app: App) -> None:
    user = app.user()
    shown = order(app, user, ("mug", 3), ("dark", 1))
    assert (shown["state"], shown["total_cents"], shown["run"]) == ("proposed", 5050, None)
    order_id = shown["order_id"]
    assert query(app.dsn, LINES_HELD, (order_id,)) == [
        (1, "mug", "Hearth Stoneware Mug", 1200, 3),
        (2, "dark", "Lantern Dark Roast", 1450, 1),
    ]
    held = query(
        app.dsn,
        "SELECT p.amount_cents, p.recipient, p.state, u.username,"
        " p.expires_at - p.created_at = interval '10 minutes'"
        " FROM app_proposals p JOIN app_users u ON u.user_id = p.user_id WHERE p.proposal_id = %s",
        (order_id,),
    )
    assert held == [(5050, shown["recipient"], "proposed", user.username, True)]
    assert read(app, user, order_id).json() == {**shown, "ledger": []}
    # What is stored is what is shown, whatever the catalogue says later.
    query(app.dsn, "UPDATE app_order_lines SET name = 'Old' WHERE proposal_id = %s", (order_id,))
    assert {line["name"] for line in read(app, user, order_id).json()["lines"]} == {"Old"}


def drink(option_id: str, quantity: int = 1) -> dict[str, Any]:
    return {"product_id": "flat", "option_id": option_id, "quantity": quantity}


OPTIONS_HELD = (
    "SELECT position, product_id, option_id, option_name FROM app_order_lines"
    " WHERE proposal_id = %s ORDER BY position"
)


def test_an_order_is_stored_with_the_milk_of_its_drinks_and_is_paid(app: App) -> None:
    """Ticket 6c.1 (#241), AC3 and AC4."""
    user = app.user()
    lines = [drink("oat", 2), drink("none"), {"product_id": "mug", "quantity": 1}]
    shown = order(app, user, lines=lines)
    held = query(app.dsn, OPTIONS_HELD, (shown["order_id"],))
    assert held == [
        (1, "flat", "oat", "oat milk"),
        (2, "flat", "none", "no milk"),
        (3, "mug", None, None),
    ]
    assert shown["total_cents"] == 3 * 460 + 1200
    assert [line["option_name"] for line in shown["lines"]] == ["oat milk", "no milk", None]
    assert read(app, user, shown["order_id"]).json() == {**shown, "ledger": []}
    paid(app, user, shown["order_id"])
    assert statement(app, user)["total_cents"] == shown["total_cents"]
    (listed,) = app.request("GET", "/api/orders", user=user).json()["orders"]
    assert listed["lines"] == shown["lines"]


def test_ac2_an_order_that_is_refused_stores_nothing(app: App) -> None:
    user = app.user()
    refused = {
        "unknown_option": ([drink("oat"), drink("soy")], "a@example.test"),
        "repeated_product": ([drink("oat"), drink("oat")], "a@example.test"),
        "unknown_product": ([{"product_id": "latte", "quantity": 1}], "a@example.test"),
        "quantity_out_of_range": ([{"product_id": "mug", "quantity": 11}], "a@example.test"),
        "invalid_recipient": (DEFAULT, "a@example.test\x00"),
    }
    for code, (lines, recipient) in refused.items():
        body = {"lines": lines, "recipient": recipient}
        assert answer(app.request("POST", "/api/orders", body, user)) == (422, {"error": code})
    assert query(app.dsn, PROPOSALS_OF, (user_id_of(app.dsn, user),)) == [(0,)]


def two_lines() -> tuple[OrderLine, ...]:
    return OrderLine("dark", "Lantern Dark Roast", 1450, 2), OrderLine("mug", "A Mug", 1200, 1)


def test_ac2_an_order_whose_second_line_fails_leaves_no_row(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id, order_id = user_id_of(app.dsn, app.user()), secrets.token_hex(16)
    failing = postgres.ADD_LINE.replace("VALUES (%s, %s,", "VALUES (%s, 1 / (2 - %s::integer),")
    assert failing != postgres.ADD_LINE
    monkeypatch.setattr(postgres, "ADD_LINE", failing)
    with pytest.raises(psycopg.errors.DivisionByZero):
        PostgresStore(app.dsn).make_order(user_id, order_id, two_lines(), "a@example.test", 600.0)
    assert tables_holding(app.dsn, order_id) == {}


# --- AC3: one run of the order's total and address --------------------------------------------


def test_ac3_of_8_confirmations_of_one_order_at_once_one_starts_a_run_of_its_total(
    app: App,
) -> None:
    user = app.user()
    shown = order(app, user)
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: confirm(app, user, shown["order_id"]), range(8)))
    assert sorted(reply.status_code for reply in replies) == [202] + [409] * 7
    ((run_id, _),) = runs_of(app.dsn, user)
    assert app.run(user, run_id)["status"] == "run_complete"
    assert rows(app.dsn, run_id) == {"payments": 1, "email": 1}
    # The ledgers keep the hash of each call: the total and the address are the order's.
    charge, notify = w1.script(DEFAULT_TOTAL, shown["recipient"])["plan", w1.PLAN_STEP]
    for service, call in (("payments", charge), ("email", notify)):
        table = contract.LEDGER_TABLES[service]
        held = query(app.dsn, f"SELECT args_hash FROM {table} WHERE run_id = %s", (run_id,))
        assert held == [(args_hash(call.args),)]
    after = read(app, user, shown["order_id"]).json()
    assert (after["state"], after["run"]["run_id"]) == ("confirmed", run_id)
    assert (after["run"]["status"], len(after["ledger"])) == ("run_complete", 2)
    assert answer(confirm(app, user, shown["order_id"])) == NOT_CONFIRMABLE


def test_ac3_an_expired_order_is_refused_and_a_payment_s_proposal_is_no_order(app: App) -> None:
    user = app.user()
    order_id = order(app, user)["order_id"]
    proposal_id = without_lines(app.dsn, order(app, user)["order_id"])
    assert answer(confirm(app, user, proposal_id)) == NOT_FOUND
    assert answer(read(app, user, proposal_id)) == NOT_FOUND
    listed = app.request("GET", "/api/orders", user=user).json()["orders"]
    assert [each["order_id"] for each in listed] == [order_id]
    expire(app.dsn, order_id)
    assert read(app, user, order_id).json()["state"] == "expired"
    assert answer(confirm(app, user, order_id)) == NOT_CONFIRMABLE
    assert runs_of(app.dsn, user) == []


# --- AC4: the user's own orders ---------------------------------------------------------------


def test_ac4_another_user_s_order_is_unknown_on_every_route_that_names_one(app: App) -> None:
    alice, bob = app.user(), app.user()
    first, second = order(app, alice), order(app, alice, ("press", 1))
    listed = app.request("GET", "/api/orders", user=alice).json()
    assert listed == {"orders": [first, second]}
    for asks in (read, confirm):
        other, never = asks(app, bob, first["order_id"]), asks(app, bob, UNKNOWN)
        assert answer(other) == answer(never) == NOT_FOUND
        assert other.content == never.content
        assert asks(app, bob, "%00").status_code == 404
    assert app.request("GET", "/api/orders", user=bob).json() == {"orders": []}
    assert runs_of(app.dsn, alice) == runs_of(app.dsn, bob) == []
    # The store's own statements are bound to the user too, whatever a route does.
    store, bob_id = PostgresStore(app.dsn), user_id_of(app.dsn, bob)
    assert store.order(bob_id, first["order_id"]) is None
    with pytest.raises(ConfirmRefusedError, match="not_found"):
        store.confirm(bob_id, first["order_id"], "app-never")


# --- AC5: the statement -----------------------------------------------------------------------


def test_ac5_an_order_charged_twice_has_two_lines_and_one_with_the_fix_has_one(app: App) -> None:
    alice, bob = app.user(), app.user()
    assert statement(app, alice) == {"lines": [], "total_cents": 0}
    twice = order(app, alice)["order_id"]
    app.choose(alice, fix="none", next_fault="T4")
    run_id = paid(app, alice, twice)
    assert rows(app.dsn, run_id) == {"payments": 2, "email": 1}
    once = order(app, alice, ("grinder", 1))["order_id"]
    app.choose(alice, fix="both", next_fault="T4")
    paid(app, alice, once)
    order(app, alice)  # not confirmed
    # A typed payment of an earlier start is no order, and Bob's charge is Bob's.
    paid(app, alice, typed := order(app, alice)["order_id"])
    without_lines(app.dsn, typed)
    paid(app, bob, theirs := order(app, bob, ("press", 1))["order_id"])

    shown = statement(app, alice)
    held = query(
        app.dsn,
        "SELECT effect_id, committed_at FROM payments_ledger WHERE run_id = %s ORDER BY effect_id",
        (run_id,),
    )
    assert [line["effect_id"] for line in shown["lines"][:2]] == [row[0] for row in held]
    amounts = [(line["order_id"], line["amount_cents"]) for line in shown["lines"]]
    assert amounts == [(twice, DEFAULT_TOTAL), (twice, DEFAULT_TOTAL), (once, 4500)]
    assert shown["total_cents"] == 2 * DEFAULT_TOTAL + 4500
    assert all(line["charged_at"].endswith("+00:00") for line in shown["lines"])
    assert [line["order_id"] for line in statement(app, bob)["lines"]] == [theirs]


# --- AC6: an order goes with its account, and an expired one at the next ----------------------


def test_ac6_the_deletion_leaves_no_trace_of_the_orders_and_another_s_whole(app: App) -> None:
    alice, bob = app.user(), app.user()
    confirmed, unconfirmed = order(app, alice), order(app, alice, ("travel", 4))
    run_id = paid(app, alice, confirmed["order_id"])
    kept = order(app, bob)
    traces = [run_id, *(each[key] for each in (confirmed, unconfirmed) for key in KEYS)]
    for each in (confirmed, unconfirmed):
        assert "app_order_lines" in tables_holding(app.dsn, each["order_id"])
        assert "app_proposals" in tables_holding(app.dsn, each["recipient"])

    end(app.dsn, run_id, 61)
    body = {"password": alice.password}
    assert app.request("DELETE", "/api/account", body, alice).status_code == 204

    for value in traces:
        assert tables_holding(app.dsn, value) == {}
    orphans = "SELECT count(*) FROM app_order_lines l WHERE NOT EXISTS"
    where = "(SELECT 1 FROM app_proposals p WHERE p.proposal_id = l.proposal_id)"
    assert query(app.dsn, f"{orphans} {where}") == [(0,)]
    assert read(app, bob, kept["order_id"]).json() == {**kept, "ledger": []}


KEYS = ("order_id", "recipient")


def test_ac6_an_expired_order_goes_with_its_lines_at_its_user_s_next_one(app: App) -> None:
    alice, bob = app.user(), app.user()
    late, theirs = order(app, alice)["order_id"], order(app, bob)["order_id"]
    for order_id in (late, theirs):
        expire(app.dsn, order_id)
    new = order(app, alice)["order_id"]
    assert tables_holding(app.dsn, late) == {}
    assert len(query(app.dsn, LINES_HELD, (new,))) == 2
    assert len(query(app.dsn, LINES_HELD, (theirs,))) == 2
    assert answer(read(app, alice, late)) == NOT_FOUND


def test_ac6_an_order_and_the_deletion_of_its_account_do_not_deadlock(app: App) -> None:
    """ADR 0013, Section 4: the expired order is deleted and committed before the new one waits
    for the user's row, which the deletion holds while it needs that expired order."""
    user = app.user()
    user_id, late = user_id_of(app.dsn, user), order(app, user)["order_id"]
    expire(app.dsn, late)
    new = secrets.token_hex(16)
    asked = (user_id, new, two_lines(), "gone@example.test", 600.0)
    with ThreadPoolExecutor(1) as pool, psycopg.connect(app.dsn) as holder:
        holder.execute(LOCK_USER, (user_id,))
        ordering = pool.submit(PostgresStore(app.dsn).make_order, *asked)
        waits_for_a_lock(app.dsn, ordering, "INSERT INTO app_proposals")
        assert tables_holding(app.dsn, late) == {}
        holder.execute(postgres.DELETE_USER, (user_id,))
        holder.commit()
        assert ordering.result(timeout=30) is None
    assert tables_holding(app.dsn, new) == {}


# --- AC7: a database of the version before ----------------------------------------------------

# The tables as v0.3.0's Sprint 5b left them, before the shop: what `make app-up` had made.
TABLES_BEFORE = (
    "CREATE TABLE app_users (user_id BIGSERIAL PRIMARY KEY, username TEXT NOT NULL UNIQUE,"
    " password_hash TEXT NOT NULL, consent_version TEXT NOT NULL,"
    " consented_at TIMESTAMPTZ NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE TABLE app_sessions (token_hash TEXT PRIMARY KEY,"
    " user_id BIGINT NOT NULL REFERENCES app_users ON DELETE CASCADE,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL)",
    "CREATE TABLE app_proposals (proposal_id TEXT PRIMARY KEY,"
    " user_id BIGINT NOT NULL REFERENCES app_users ON DELETE CASCADE,"
    " amount_cents INTEGER NOT NULL, recipient TEXT NOT NULL,"
    " state TEXT NOT NULL CHECK (state IN ('proposed', 'confirmed')),"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL)",
    "CREATE TABLE app_runs (run_id TEXT PRIMARY KEY,"
    " user_id BIGINT NOT NULL REFERENCES app_users ON DELETE CASCADE,"
    " proposal_id TEXT NOT NULL UNIQUE REFERENCES app_proposals ON DELETE CASCADE,"
    " fix TEXT NOT NULL, fault TEXT NOT NULL, status TEXT NOT NULL"
    " CHECK (status IN ('started', 'run_complete', 'run_failed', 'interrupted')),"
    " restarts INTEGER NULL, started_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " ended_at TIMESTAMPTZ NULL)",
)


@pytest.fixture
def before(dsn: str) -> Iterator[tuple[str, User]]:
    """A database of its own with the tables of the version before, and an account of it that
    agreed to version 1 and has one payment, ended an hour ago."""
    name = sql.Identifier(f"eoa_before_{uuid.uuid4().hex[:12]}")
    query(dsn, sql.SQL("CREATE DATABASE {}").format(name))
    try:
        older = make_conninfo(dsn, dbname=name.as_string().strip('"'))
        for statement_before in TABLES_BEFORE:
            query(older, statement_before)
        user = User(f"it-{uuid.uuid4().hex[:16]}", f"password {uuid.uuid4().hex}")
        query(
            older,
            "INSERT INTO app_users (username, password_hash, consent_version, consented_at)"
            " VALUES (%s, %s, '1', now())",
            (user.username, Hasher().hash(user.password)),
        )
        query(
            older,
            "INSERT INTO app_proposals"
            " (proposal_id, user_id, amount_cents, recipient, state, expires_at)"
            " SELECT %s, user_id, 1250, 'old@example.test', 'confirmed', now() FROM app_users",
            (UNKNOWN,),
        )
        query(
            older,
            "INSERT INTO app_runs"
            " (run_id, user_id, proposal_id, fix, fault, status, restarts, ended_at)"
            " SELECT 'app-before', user_id, %s, 'both', 'none', 'run_complete', 0,"
            " now() - interval '1 hour' FROM app_users",
            (UNKNOWN,),
        )
        yield older, user
    finally:
        query(dsn, sql.SQL("DROP DATABASE {} WITH (FORCE)").format(name))


def test_ac7_a_database_of_the_version_before_starts_and_keeps_its_accounts(
    before: tuple[str, User], tmp_path: Path
) -> None:
    older, alice = before
    with serving(older, tmp_path / "output.log") as app:
        assert app.login(alice).status_code == 200
        (run,) = app.request("GET", "/api/runs", user=alice).json()["runs"]
        assert (run["run_id"], run["amount_cents"]) == ("app-before", 1250)
        assert app.request("GET", "/api/orders", user=alice).json() == {"orders": []}
        # No tool service has started on this database: there is no ledger to read.
        assert statement(app, alice) == {"lines": [], "total_cents": 0}
        # Its payment is no order, and the routes that made it are gone (#211).
        assert answer(confirm(app, alice, UNKNOWN)) == NOT_FOUND
        for path in ("/api/proposals", f"/api/proposals/{UNKNOWN}/confirm"):
            assert app.request("POST", path, {"text": "Charge 5 dollars"}, alice).status_code == 404
        asked = app.request("POST", "/api/assistant", {"text": "2 dark"}, alice)
        assert asked.json()["lines"][0]["product_id"] == "dark"

        body = {"lines": DEFAULT, "recipient": "a@example.test"}
        refused = app.request("POST", "/api/orders", body, alice)
        assert answer(refused) == (422, {"error": "consent_required"})
        assert query(older, "SELECT count(*) FROM app_proposals") == [(1,)]
        assert query(older, "SELECT count(*) FROM app_order_lines") == [(0,)]

        # A new account of the same database shops, and the old one can be deleted.
        bob = app.user()
        kept = order(app, bob)["order_id"]
        password = {"password": alice.password}
        assert app.request("DELETE", "/api/account", password, alice).status_code == 204
        assert tables_holding(older, alice.username) == {}
        assert read(app, bob, kept).status_code == 200


# --- ticket 6c.1 (#241), AC5: a database made by v0.3.0 -----------------------------------------

# The two tables that v0.3.0's shop added to those of `TABLES_BEFORE`, as it made them.
TABLES_OF_V0_3_0 = (
    "CREATE TABLE app_order_lines ("
    "proposal_id TEXT NOT NULL REFERENCES app_proposals ON DELETE CASCADE,"
    " position INTEGER NOT NULL, product_id TEXT NOT NULL, name TEXT NOT NULL,"
    " price_cents INTEGER NOT NULL,"
    " quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 10),"
    " PRIMARY KEY (proposal_id, position))",
    "CREATE TABLE app_shop_settings ("
    "user_id BIGINT PRIMARY KEY REFERENCES app_users ON DELETE CASCADE,"
    " fix TEXT NOT NULL CHECK (fix IN ('both', 'none')),"
    " next_fault TEXT NOT NULL CHECK (next_fault IN ('none', 'T3', 'T4')))",
)


@pytest.fixture
def of_v0_3_0(before: tuple[str, User]) -> tuple[str, User]:
    """The database of `before` as v0.3.0 has it: its payment is an order of two lines, and its
    account agreed to version 2."""
    older, user = before
    for statement_before in TABLES_OF_V0_3_0:
        query(older, statement_before)
    query(older, "UPDATE app_users SET consent_version = '2'")
    query(older, "UPDATE app_proposals SET amount_cents = 4100")
    query(
        older,
        "INSERT INTO app_order_lines VALUES (%s, 1, 'dark', 'Lantern Dark Roast', 1450, 2),"
        " (%s, 2, 'mug', 'Hearth Stoneware Mug', 1200, 1)",
        (UNKNOWN, UNKNOWN),
    )
    return older, user


def test_the_orders_of_a_database_of_v0_3_0_are_read_as_before(
    of_v0_3_0: tuple[str, User], tmp_path: Path
) -> None:
    older, alice = of_v0_3_0
    # Twice: the second start finds the columns there.
    for start in ("first", "second"):
        with serving(older, tmp_path / f"{start}.log") as app:
            assert app.login(alice).status_code == 200
            (kept,) = app.request("GET", "/api/orders", user=alice).json()["orders"]
            assert (kept["order_id"], kept["state"]) == (UNKNOWN, "confirmed")
            assert (kept["total_cents"], kept["run"]["run_id"]) == (4100, "app-before")
            assert [(line["name"], line["line_cents"]) for line in kept["lines"]] == [
                ("Lantern Dark Roast", 2900),
                ("Hearth Stoneware Mug", 1200),
            ]
            for line in kept["lines"]:
                assert (line["option_id"], line["option_name"]) == (None, None)
            assert read(app, alice, UNKNOWN).json() == {**kept, "ledger": []}
            # Its account agreed to a text that names no option, so it stores nothing new.
            body = {"lines": [drink("oat")], "recipient": "a@example.test"}
            refused = app.request("POST", "/api/orders", body, alice)
            assert answer(refused) == (422, {"error": "consent_required"})
            assert query(older, "SELECT count(*) FROM app_order_lines") == [(2,)]
    # A new account of the same database orders a drink with its milk.
    with serving(older, tmp_path / "third.log") as app:
        (made,) = order(app, app.user(), lines=[drink("oat")])["lines"]
        assert made["option_name"] == "oat milk"
        password = {"password": alice.password}
        assert app.request("DELETE", "/api/account", password, alice).status_code == 204
        assert tables_holding(older, UNKNOWN) == {}


# --- AC9: the logs ----------------------------------------------------------------------------

RUN = r"app-[0-9a-f]{32}"
# Every line the process may write, after the time, the level and the logger's name. A quantity is
# one digit, which no search could tell from another number, so the lines are held to these forms.
FORMS = (
    r"warm-up done seconds=\d+\.\d{3}",
    r"start: \d+ runs were left started and are interrupted",
    r"serving on 127\.0\.0\.1:\d+",
    r"register: an account was created",
    r"login: user \d+",
    r"order [a-z_]+ seconds=\d+\.\d{3}",
    r"assistant: user \d+ (?:has a basket|has a choice of products|was refused, [a-z_]+)",
    r"order: user \d+ has an order",
    r"settings: user \d+ changed them",
    rf"confirm: user \d+ started run {RUN}",
    rf"run {RUN}: run_complete \(answered 200\)",
    rf"lookup: run {RUN} (?:ended, run_complete|is not shown ended \(\w+\))",
    r"delete: user \d+ was deleted with its data",
)
LINE = rf"\d{{4}}-\d\d-\d\d [\d:,]+ INFO eoa\.[a-z.]+ (?:{'|'.join(FORMS)})"


def shopping(app: App) -> list[str]:
    """A customer's way from the registration to the deletion: the values no log may hold."""
    user, text = app.user(), f"7 travel for {uuid.uuid4().hex}"
    asked = app.request("POST", "/api/assistant", {"text": text}, user).json()["lines"]
    assert [line["quantity"] for line in asked] == [7]
    wished = {"wish": {"served": "iced", "strength": "strong"}}
    chosen = app.request("POST", "/api/assistant", wished, user).json()["products"]
    assert [each["product_id"] for each in chosen] == ["brew"]
    made = order(app, user, ("travel", 7), ("press", 1))
    order(app, user)  # one that is never confirmed
    bad = {"lines": [{"product_id": text, "quantity": 7}], "recipient": made["recipient"]}
    assert app.request("POST", "/api/orders", bad, user).status_code == 422
    bad = {"lines": DEFAULT, "recipient": f"{made['recipient']} {user.username}"}
    assert app.request("POST", "/api/orders", bad, user).status_code == 422
    run_id = paid(app, user, made["order_id"])
    assert read(app, user, made["order_id"]).status_code == 200
    assert statement(app, user)["total_cents"] == made["total_cents"] == 20000
    assert confirm(app, user, made["order_id"]).status_code == 409
    end(app.dsn, run_id, 61)
    password = {"password": user.password}
    assert app.request("DELETE", "/api/account", password, user).status_code == 204
    values = [user.username, user.password, text, made["recipient"], made["order_id"]]
    for line in (*made["lines"], *asked):
        values += [line["product_id"], line["name"], line["price_cents"], line["line_cents"]]
    for each in chosen:  # not its price, whose three digits a time in the log may have
        values += [each["product_id"], each["name"], each["reason"], "iced", "strong"]
    return [str(value) for value in (*values, made["total_cents"])]


def written(values: list[str], text: str) -> list[str]:
    return [value for value in values if re.search(rf"\b{re.escape(value)}\b", text)]


def test_ac9_the_output_of_the_process_holds_no_value_of_an_order(app: App) -> None:
    values = shopping(app)
    output = app.output()
    for done in ("assistant: user", "order: user", "confirm: user", "delete: user"):
        assert done in output, "the search is not of an empty output"
    assert [line for line in output.splitlines() if not re.fullmatch(LINE, line)] == []
    assert written([*values, *app.secrets], output) == []


def test_ac9_postgres_s_own_log_holds_no_value_of_an_order(app: App) -> None:
    ((data_directory,),) = query(app.dsn, "SHOW data_directory")
    log = Path(data_directory).parent / "postgres.log"
    if not log.is_file():
        pytest.skip("Postgres's log is another container's output here, not a file to read")
    before = log.stat().st_size
    values = shopping(app)
    # What the application avoids, done on purpose: the log is the right one, and it is not empty.
    with pytest.raises(psycopg.errors.UndefinedTable):
        query(app.dsn, "SELECT 1 FROM no_such_table_of_the_shop")
    lines = log.read_bytes()[before:].decode("utf-8", errors="replace").splitlines()
    assert any("no_such_table_of_the_shop" in line for line in lines)
    ours = [line for line in lines if "no_such_table_of_the_shop" not in line]
    # No statement failed, so none is written: an error, its detail or a statement is the one way
    # a quantity could get there. A checkpoint's line is of numbers of its own.
    kinds = re.compile(r"\b(?:ERROR|FATAL|PANIC|WARNING|DETAIL|CONTEXT|STATEMENT|PARAMETERS):")
    assert [line for line in ours if kinds.search(line)] == []
    texts = [line.partition("LOG:")[2] for line in ours if "LOG:  checkpoint" not in line]
    assert written(values, "\n".join(texts)) == []


def test_ac9_postgres_is_set_to_log_no_statement_and_no_parameter(app: App) -> None:
    settings = {
        "log_statement": "none",
        "log_duration": "off",
        "log_min_duration_statement": "-1",
        "log_min_duration_sample": "-1",
        "log_transaction_sample_rate": "0",
        "log_parameter_max_length_on_error": "0",
    }
    asked = "SELECT name, setting FROM pg_settings WHERE name = ANY(%s)"
    assert dict(query(app.dsn, asked, (list(settings),))) == settings
