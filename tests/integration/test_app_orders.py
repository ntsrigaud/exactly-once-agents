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

It skips where `test_app.py` does.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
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

    from eoa.app import postgres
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


def confirm(app: App, user: User, order_id: str, **chosen: str) -> Any:
    return app.request("POST", f"/api/orders/{order_id}/confirm", chosen, user)


def paid(app: App, user: User, order_id: str, **chosen: str) -> str:
    """Confirm the order and wait for its run's end: the run's id."""
    reply = confirm(app, user, order_id, **chosen)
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


# --- AC1 and AC2: the assistant, and an order with its lines ----------------------------------


def test_ac1_the_assistant_answers_from_the_catalogue_and_no_table_holds_the_text(app: App) -> None:
    user, marker = app.user(), f"gift for {uuid.uuid4().hex}"
    reply = app.request("POST", "/api/assistant", {"text": f"2 dark, {marker}"}, user)
    (line,) = reply.json()["lines"]
    assert (line["product_id"], line["quantity"], line["line_cents"]) == ("dark", 2, 2900)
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


def test_ac2_an_order_that_is_refused_stores_nothing(app: App) -> None:
    user = app.user()
    refused = {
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
    proposal_id = app.propose(user)["proposal_id"]
    assert answer(app.confirm(user, order_id)) == NOT_FOUND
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
        store.confirm(bob_id, first["order_id"], "app-never", "both", "none", order=True)


# --- AC5: the statement -----------------------------------------------------------------------


def test_ac5_an_order_charged_twice_has_two_lines_and_one_with_the_fix_has_one(app: App) -> None:
    alice, bob = app.user(), app.user()
    assert statement(app, alice) == {"lines": [], "total_cents": 0}
    twice = order(app, alice)["order_id"]
    run_id = paid(app, alice, twice, fix="none", fault="T4")
    assert rows(app.dsn, run_id) == {"payments": 2, "email": 1}
    once = order(app, alice, ("grinder", 1))["order_id"]
    paid(app, alice, once, fix="both", fault="T4")
    order(app, alice)  # not confirmed
    # A payment typed to the old request is no order, and Bob's charge is Bob's.
    old = app.confirm(alice, app.propose(alice)["proposal_id"]).json()["run_id"]
    assert app.run(alice, old)["status"] == "run_complete"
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
